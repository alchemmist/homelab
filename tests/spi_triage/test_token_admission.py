"""SPI-only synthetic payloads and deterministic ledger clocks; no live inference."""

import json
import os
import tempfile
import time
import unittest
from typing import TYPE_CHECKING, cast, override
from unittest.mock import Mock, patch

import pytest
import test_triage as f

if TYPE_CHECKING:
    from email.message import Message
from core import MATCH_SCHEMA, REPORT_SCHEMA, Failure, Store
from integrations import Model

GOOD = {
    "issue_number": 0,
    "reason": "Distinct cause; no supporting overlap.",
    "confidence": "low",
}

TOKEN_BUDGET = 30000
LEGACY_BATCH_LIMIT = 12
PROGRESS_SAMPLES_MIN = 10
ADMISSION_CYCLES = 3
LEGACY_REVIEW_ROUNDS = 3
FINALIST_PAIR = 2
DEFERRED_RETRY_SECONDS = 60
RATE_TOKENS_REMAINING = 4155
RATE_RESET_SECONDS = 60


class AdmissionTests(unittest.TestCase):
    """Tests for token admission rules."""

    @override
    def setUp(self) -> None:
        """Create the admission store fixture."""
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name + "/db")

    @override
    def tearDown(self) -> None:
        """Close the admission store fixture."""
        self.tmp.cleanup()

    def test_restart_parallel_and_window(self) -> None:
        """Verify reservations survive restart, parallelism and windows."""
        r = self.store.reserve_llm(15000, now=100)
        assert r is not None
        with pytest.raises(Failure):
            Store(self.store.path).reserve_llm(1, now=101)
        self.store.finish_llm(r, now=110)
        s = Store(self.store.path)
        r = s.reserve_llm(15000, now=111)
        assert r is not None
        s.finish_llm(r, now=111)
        with pytest.raises(Failure) as e:
            s.reserve_llm(1, now=170.999)
        assert e.value.code == "LLM_ADMISSION_DEFERRED"
        s.reserve_llm(1, now=171)

    def test_rpm_and_crash_expiry(self) -> None:
        """Verify RPM limits and crash expiry behavior."""
        for t in (1, 2, 3):
            r = self.store.reserve_llm(1, now=t)
            assert r is not None
            self.store.finish_llm(r, now=t)
        with pytest.raises(Failure):
            self.store.reserve_llm(1, now=4)
        r = self.store.reserve_llm(1, timeout=10, now=64)
        with pytest.raises(Failure):
            Store(self.store.path).reserve_llm(1, now=134.99)
        Store(self.store.path).reserve_llm(1, now=135)

    def test_no_usage_refund_and_impossible(self) -> None:
        """Verify unused reservations never refund the impossible."""
        r = self.store.reserve_llm(30000, now=1)
        assert r is not None
        self.store.finish_llm(r, actual=1, now=2)
        with pytest.raises(Failure):
            self.store.reserve_llm(1, now=3)
        with pytest.raises(Failure) as e:
            self.store.reserve_llm(30001, now=100)
        assert e.value.code == "LLM_REQUEST_TOO_LARGE"

    @patch.dict(os.environ, {"SPI_TOKEN_ACCOUNTING_MODE": "byte-bound-v1"})
    def test_serialized_schema_output_and_analysis(self) -> None:
        """Verify serialized schema output and analysis admission."""
        m = Model(Mock(), "fake", store=self.store)
        for schema, output in ((MATCH_SCHEMA, 768), (REPORT_SCHEMA, 2500)):
            body = m.payload("task", {"text": '😀"\\' * 100}, schema)
            import unicodedata

            messages = cast("list[dict[str, object]]", body["messages"])
            expected = sum(
                len(unicodedata.normalize("NFC", cast("str", x["content"])).encode())
                for x in messages
            )
            expected += (
                len(json.dumps(body["response_format"], ensure_ascii=False).encode()) + 256 + output
            )
            assert m.reservation(body) == expected
            assert m.reservation(body) < len(json.dumps(body).encode()) + 2048 + output
            assert m.reservation(body) > len(cast("str", messages[1]["content"]))
        with pytest.raises(Failure) as e:
            m.call(
                "test",
                {"huge": ["x" * 12000] * 5},
                REPORT_SCHEMA,
                time.monotonic() + 20,
            )
        assert e.value.code == "LLM_REQUEST_TOO_LARGE"
        cast("Mock", m.http.request).assert_not_called()

    def test_local_compressible_and_incompressible_before_http(self) -> None:
        """Verify local sizing of compressible and incompressible content.

        The local validation image exercises the native path; the host
        remains optional.
        """
        if os.environ.get("SPI_TOKEN_ACCOUNTING_MODE") != "local-qwen-v1":
            return
        h = Mock()
        h.request.return_value = {"choices": [{"message": {"content": json.dumps(GOOD)}}]}
        m = Model(h, "fake", store=self.store)
        assert (
            m.call("test", {"huge": ["x" * 12000] * 5}, MATCH_SCHEMA, time.monotonic() + 20) == GOOD
        )
        h.request.assert_called_once()
        h.reset_mock()
        noise = "noise" * 15000
        with pytest.raises(Failure) as e:
            m.call("test", {"huge": noise}, MATCH_SCHEMA, time.monotonic() + 20)
        assert e.value.code == "LLM_REQUEST_TOO_LARGE"
        h.request.assert_not_called()

    def test_local_computed_cost_durable_clock(self) -> None:
        """Verify local computed cost uses a durable clock."""
        if os.environ.get("SPI_TOKEN_ACCOUNTING_MODE") != "local-qwen-v1":
            return
        m = Model(Mock(), "fake", store=self.store)
        assert m.counter is not None
        bodies = [
            m.payload("test", {"text": "x" * 16000 + str(i)}, MATCH_SCHEMA)
            for i in range(ADMISSION_CYCLES)
        ]
        costs = [m.counter.reservation(b) for b in bodies]
        with patch.dict(os.environ, {"SPI_TOKEN_ACCOUNTING_MODE": "byte-bound-v1"}):
            legacy = Model(Mock(), "fake")
        assert sum(costs) <= TOKEN_BUDGET
        assert sum(legacy.reservation(b) for b in bodies) > TOKEN_BUDGET
        s = self.store
        for i, cost in enumerate(costs):
            now = 100 + i * 2
            r = s.reserve_llm(cost, now=now)
            assert r is not None
            with pytest.raises(Failure) as e:
                Store(s.path).reserve_llm(1, now=now + 0.1)
            assert e.value.code == "LLM_ADMISSION_DEFERRED"
            s.finish_llm(r, actual=1, now=now + 1)
            s = Store(s.path)
        with s.db() as db:
            assert [
                r[0] for r in db.execute("select tokens from llm_admission order by id")
            ] == costs
        with pytest.raises(Failure):
            s.reserve_llm(1, now=161.999)
        r = s.reserve_llm(costs[0], now=162)
        assert r is not None
        s.finish_llm(r, actual=TOKEN_BUDGET, now=163)
        with Store(s.path).db() as db:
            assert (
                db.execute("select tokens from llm_admission where id=?", (r,)).fetchone()[0]
                == TOKEN_BUDGET
            )
        with pytest.raises(Failure):
            Store(s.path).reserve_llm(1, now=223.999)
        Store(s.path).reserve_llm(1, now=224)

    def test_actual_call_uses_shared_admission(self) -> None:
        """Verify actual calls use the shared admission gates."""
        h = Mock()
        h.request.return_value = {
            "choices": [{"message": {"content": json.dumps(GOOD)}}],
            "usage": {"total_tokens": 50},
        }
        m = Model(h, "fake", store=self.store)
        for _ in range(ADMISSION_CYCLES):
            assert m.call("test", {}, MATCH_SCHEMA, time.monotonic() + 20) == GOOD
        with pytest.raises(Failure):
            Model(h, "fake", store=Store(self.store.path)).call(
                "test", {}, MATCH_SCHEMA, time.monotonic() + 20
            )
        assert h.request.call_count == ADMISSION_CYCLES

    def test_all120_and_oversized_single_excerpt(self) -> None:
        """Verify all-120 handling and oversized excerpts."""
        issues = [
            {"number": i, "body": "a" * 6000, "recent_comments": ["b" * 1200] * 3}
            for i in range(120)
        ]
        m = Model(Mock(), "fake", store=self.store)
        seen: list[object] = []
        saved: list[object] = []

        def call(
            task: str, data: object, schema: dict[str, object], _deadline: float
        ) -> dict[str, object]:
            assert m.reservation(m.payload(task, data, schema)) <= TOKEN_BUDGET
            payload = cast("dict[str, object]", data)
            open_issues = cast("list[dict[str, object]]", payload["open_issues"])
            assert len(open_issues) <= LEGACY_BATCH_LIMIT
            seen.extend(x["number"] for x in open_issues)
            return dict(GOOD)

        object.__setattr__(m, "call", call)
        result = m.match(f.event(), issues, on_progress=saved.append)
        assert seen == list(range(120))
        assert result["reviewed_numbers"] == seen
        assert len(saved) > PROGRESS_SAMPLES_MIN
        seen.clear()
        m.match(f.event(), issues, progress=saved[-1])
        assert seen == []

    def test_legacy_partition_not_reinterpreted(self) -> None:
        """Verify legacy partitions are not reinterpreted.

        The unbound legacy proof must be reviewed again.
        """
        issues = [{"number": i} for i in range(25)]
        from core import digest

        progress = {"signature": digest(issues), "decisions": [GOOD]}
        m = Model(Mock(), "fake", store=self.store)
        saved: list[object] = []
        review = Mock(return_value=GOOD)
        object.__setattr__(m, "call", review)
        m.match(f.event(), issues, progress=progress, on_progress=saved.append)
        last = cast("dict[str, object]", saved[-1])
        assert cast("list[dict[str, object]]", last["reviews"])[0]["ids"] == list(
            range(LEGACY_BATCH_LIMIT)
        )
        assert review.call_count == LEGACY_REVIEW_ROUNDS

    def test_reset_delay_not_claim_backoff(self) -> None:
        """Verify result reset delay is not treated as claim backoff."""
        key = cast("str", self.store.enqueue(f.event())["job_id"])
        for _ in range(20):
            self.store.fail(key, "LLM_ADMISSION_DEFERRED", retry_after=DEFERRED_RETRY_SECONDS)
        job = self.store.get(key)
        assert job["state"] == "retry"
        assert (
            DEFERRED_RETRY_SECONDS + 1
            <= cast("float", job["available"]) - cast("float", job["updated"])
            <= DEFERRED_RETRY_SECONDS + 3
        )
        self.store.fail(key, "LLM_HTTP_401")
        with self.store.db() as c:
            assert c.execute("select failures from job_failure_budget").fetchone()[0] == 1

    def test_final_comparison_resume_and_budget(self) -> None:
        """Verify final comparisons resume within budget."""
        issues = [{"number": i, "body": "x" * 6000} for i in range(1, 31)]
        m = Model(Mock(), "fake", store=self.store)
        saved: list[object] = []
        calls: list[list[object]] = []

        def choose(
            task: str, data: object, schema: dict[str, object], _deadline: float
        ) -> dict[str, object]:
            assert m.reservation(m.payload(task, data, schema)) <= TOKEN_BUDGET
            payload = cast("dict[str, object]", data)
            open_issues = cast("list[dict[str, object]]", payload["open_issues"])
            ids = [x["number"] for x in open_issues]
            calls.append(ids)
            landmark = [s for s in saved if isinstance(s, dict) and "selection" in s]
            if len(ids) == FINALIST_PAIR and not landmark:
                return {**GOOD, "issue_number": ids[0]}
            if len(ids) == FINALIST_PAIR:
                msg = "LLM_ADMISSION_DEFERRED"
                raise Failure(msg, retry_after=DEFERRED_RETRY_SECONDS + 1)
            return {**GOOD, "issue_number": ids[0]}

        object.__setattr__(m, "call", choose)
        with pytest.raises(Failure):
            m.match(f.event(), issues, on_progress=saved.append)
        assert "selection" in cast("dict[str, object]", saved[-1])

        def resume(
            task: str, data: object, schema: dict[str, object], deadline: float
        ) -> dict[str, object]:
            del task, schema, deadline
            payload = cast("dict[str, object]", data)
            issue = cast("dict[str, object]", cast("list[object]", payload["open_issues"])[0])
            return {**GOOD, "issue_number": issue["number"]}

        resumed = Mock(side_effect=resume)
        object.__setattr__(m, "call", resumed)
        result = m.match(f.event(), issues, progress=saved[-1])
        assert result["reviewed_numbers"] == list(range(1, 31))
        assert resumed.call_count == 1

    def test_invalid_output_finite_not_hidden_by_admission(self) -> None:
        """Verify invalid outputs fail finitely despite admission."""
        h = Mock()
        h.request.return_value = {"choices": [{"message": {"content": "bad JSON"}}]}
        m = Model(h, "fake", store=self.store)
        with pytest.raises(Failure) as e:
            m.call("test", {}, MATCH_SCHEMA, time.monotonic() + 30)
        assert e.value.code == "LLM_INVALID_MODEL_SCHEMA"
        from core import LLM_TRANSIENT

        assert e.value.code not in LLM_TRANSIENT
        assert h.request.call_count == 1

    def test_numeric_rate_headers_allowlist_and_durable_metadata(self) -> None:
        """Verify numeric rate headers pass the allowlist durably."""
        import urllib.error

        from integrations import HTTP

        h = HTTP()
        h.opener = Mock()
        h.opener.open.side_effect = urllib.error.HTTPError(
            "http://internal",
            429,
            "body not retained",
            cast(
                "Message[str, str]",
                {
                    "x-ratelimit-remaining-tokens": "4155",
                    "x-ratelimit-reset-tokens": "60",
                    "x-ratelimit-remaining-requests": "NaN",
                    "X-Unknown": "private",
                },
            ),
            None,
        )
        with pytest.raises(Failure) as e:
            h.request("POST", "http://internal")
        assert e.value.retry_after == RATE_RESET_SECONDS
        assert e.value.rate_metadata == {
            "tokens_remaining": float(RATE_TOKENS_REMAINING),
            "tokens_reset": float(RATE_RESET_SECONDS),
            "retry_after": RATE_RESET_SECONDS,
        }
        key = cast("str", self.store.enqueue(f.event())["job_id"])
        self.store.fail(
            key,
            "LLM_HTTP_429",
            retry_after=e.value.retry_after,
            rate_metadata={**e.value.rate_metadata, "body": "not allowed"},
        )
        with self.store.db() as c:
            data = json.loads(c.execute("select metadata from llm_rate_metadata").fetchone()[0])
        assert "body" not in data
        assert data["tokens_remaining"] == RATE_TOKENS_REMAINING

    def test_local_proxy_modeled_precheck_and_settlement(self) -> None:
        """Verify local proxy precheck and settlement accounting.

        Uses the actual installed 1.105.1 text estimator and reconciliation
        semantics: pre-call checks current + raw chars//4 + explicit cap >
        limit; success settles actual-reserved, errors without usage refund
        fully. Floor-dominant raw whitespace survives trimming: two such
        requests cannot overlap the local minute even when proxy refunds
        to 1.
        """
        if os.environ.get("SPI_TOKEN_ACCOUNTING_MODE") != "local-qwen-v1":
            return
        m = Model(Mock(), "fake", store=self.store)
        assert m.counter is not None
        proxy_current = 0
        for i in range(ADMISSION_CYCLES):
            body = m.payload("test", {"text": "x" * 16000 + str(i)}, MATCH_SCHEMA)
            cost = m.counter.reservation(body)
            messages = cast("list[dict[str, object]]", body["messages"])
            proxy = sum(len(cast("str", x["content"])) for x in messages) // 4 + cast(
                "int", body["max_tokens"]
            )
            assert cost >= proxy
            assert proxy_current + proxy <= TOKEN_BUDGET
            r = self.store.reserve_llm(cost, now=100 + i * 2)
            assert r is not None
            proxy_current += proxy
            actual = proxy if i == 0 else 1
            proxy_current += actual - proxy
            self.store.finish_llm(r, actual=actual, now=101 + i * 2)
        body = m.payload("test", {"text": " " * 100000 + "x"}, REPORT_SCHEMA)
        cost = m.counter.reservation(body)
        whitespace_messages = cast("list[dict[str, object]]", body["messages"])
        proxy = sum(len(cast("str", x["content"])) for x in whitespace_messages) // 4 + 2500
        assert cost >= proxy
        r = self.store.reserve_llm(cost, now=200)
        assert r is not None
        self.store.finish_llm(r, actual=1, now=201)
        with pytest.raises(Failure):
            self.store.reserve_llm(cost, now=202)
        self.store.reserve_llm(cost, now=262)

    def test_local_raw_bound_before_http_and_bpe(self) -> None:
        """Verify the local raw bound applies before HTTP and BPE."""
        if os.environ.get("SPI_TOKEN_ACCOUNTING_MODE") != "local-qwen-v1":
            return
        m = Model(Mock(), "fake", store=self.store)
        assert m.counter is not None
        with patch.object(m.counter, "_tokenizer") as native:
            with pytest.raises(Failure) as e:
                m.call("test", {"text": " " * 600000}, REPORT_SCHEMA, time.monotonic() + 20)
            assert e.value.code == "LLM_REQUEST_TOO_LARGE"
            native.encode.assert_not_called()
        cast("Mock", m.http.request).assert_not_called()
