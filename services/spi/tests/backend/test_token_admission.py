"""SPI-only synthetic payloads and deterministic ledger clocks; no live inference.

The ledger windows and batching budgets are pinned by these admission tests
(MINUTE_TOKEN_LIMIT, ISSUES_PER_BATCH).
"""

import hashlib
import json
import os
import string
import tempfile
import time
import unicodedata
import unittest
import urllib.error
from typing import TYPE_CHECKING, Final, Protocol, cast, override
from unittest.mock import Mock, patch

import pytest
import test_triage as f
from core import LLM_TRANSIENT, MATCH_SCHEMA, REPORT_SCHEMA, Failure, Store, digest
from integrations import HTTP, Model, _TokenCounter

if TYPE_CHECKING:
    from email.message import Message

GOOD: Final[dict[str, object]] = {
    "issue_number": 0,
    "reason": "Distinct cause; no supporting overlap.",
    "confidence": "low",
}

MINUTE_TOKEN_LIMIT: Final[int] = 30000
ISSUES_PER_BATCH: Final[int] = 12
LEGACY_REVIEW_CALLS: Final[int] = 3
PROGRESS_MIN_EVENTS: Final[int] = 10
RESET_DELAY_LOWER_BOUND: Final[int] = 61
RESET_DELAY_UPPER_BOUND: Final[int] = 63
NOMINEE_PAIR_SIZE: Final[int] = 2
RATE_REMAINING_TOKENS: Final[float] = 4155.0
TOKENS_RESET_SECONDS: Final[float] = 60.0
NOISE_LENGTH: Final[int] = 60000


class InstrumentedModel(Protocol):
    """Duck-type of integrations.Model with an instrumented batch call."""

    call: Mock

    def payload(self, task: str, data: object, schema: object) -> dict[str, object]:
        """Build the bounded HTTP request body for one completion."""
        ...

    def reservation(self, body: dict[str, object]) -> int:
        """Report the reviewed reservation, in tokens, for this request."""
        ...

    def match(
        self, event: object, issues: object, progress: object = None, **kw: object
    ) -> dict[str, object]:
        """Run the bounded match pass."""
        ...


class AdmissionTests(unittest.TestCase):
    """Shared durable LLM admission ledger against deterministic clocks."""

    tmp: tempfile.TemporaryDirectory[str]
    store: Store

    @override
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name + "/db")

    @override
    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_restart_parallel_and_window(self) -> None:
        """Reservations survive restarts, parallelism and minute windows."""
        r = cast("int", self.store.reserve_llm(15000, now=100))
        with pytest.raises(Failure):
            Store(self.store.path).reserve_llm(1, now=101)
        self.store.finish_llm(r, now=110)
        s = Store(self.store.path)
        r = cast("int", s.reserve_llm(15000, now=111))
        s.finish_llm(r, now=111)
        with pytest.raises(Failure) as e:
            s.reserve_llm(1, now=170.999)
        assert e.value.code == "LLM_ADMISSION_DEFERRED"
        s.reserve_llm(1, now=171)

    def test_rpm_and_crash_expiry(self) -> None:
        """In-flight leases expire and rate limits reset after their window."""
        for t in (1, 2, 3):
            r = cast("int", self.store.reserve_llm(1, now=t))
            self.store.finish_llm(r, now=t)
        with pytest.raises(Failure):
            self.store.reserve_llm(1, now=4)
        r = cast("int", self.store.reserve_llm(1, timeout=10, now=64))
        with pytest.raises(Failure):
            Store(self.store.path).reserve_llm(1, now=134.99)
        Store(self.store.path).reserve_llm(1, now=135)

    def test_no_usage_refund_and_impossible(self) -> None:
        """Failed reservations are not refunded and over-limit calls are refused."""
        r = cast("int", self.store.reserve_llm(MINUTE_TOKEN_LIMIT, now=1))
        self.store.finish_llm(r, actual=1, now=2)
        with pytest.raises(Failure):
            self.store.reserve_llm(1, now=3)
        with pytest.raises(Failure) as e:
            self.store.reserve_llm(30001, now=100)
        assert e.value.code == "LLM_REQUEST_TOO_LARGE"

    @patch.dict(os.environ, {"SPI_TOKEN_ACCOUNTING_MODE": "byte-bound-v1"})
    def test_serialized_schema_output_and_analysis(self) -> None:
        """Byte accounting counts serialized payload sizes, not their dumps."""
        h = Mock()
        m = Model(h, "fake", store=self.store)
        for schema, output in ((MATCH_SCHEMA, 768), (REPORT_SCHEMA, 2500)):
            body = m.payload("task", {"text": '😀"\\' * 100}, schema)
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
        h.request.assert_not_called()

    def test_local_compressible_and_incompressible_before_http(self) -> None:
        """Compressible bodies fit, incompressible noise is refused before HTTP.

        The local validation image exercises the native path; the host
        remains optional. Fixture noise is deterministic and uniformly mixed,
        and is not used for any crypto.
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
        alphabet = string.ascii_letters + string.digits
        seed = hashlib.shake_256(b"night-fixture-noise").digest(NOISE_LENGTH)
        noise = "".join(alphabet[b % len(alphabet)] for b in seed)
        with pytest.raises(Failure) as e:
            m.call("test", {"huge": noise}, MATCH_SCHEMA, time.monotonic() + 20)
        assert e.value.code == "LLM_REQUEST_TOO_LARGE"
        h.request.assert_not_called()

    def test_local_computed_cost_durable_clock(self) -> None:
        """Computed local costs stay below the byte estimator across a minute."""
        if os.environ.get("SPI_TOKEN_ACCOUNTING_MODE") != "local-qwen-v1":
            return
        m = Model(Mock(), "fake", store=self.store)
        bodies = [
            m.payload("test", {"text": "x" * 16000 + str(i)}, MATCH_SCHEMA)
            for i in range(LEGACY_REVIEW_CALLS)
        ]
        costs = [cast("_TokenCounter", m.counter).reservation(b) for b in bodies]
        with patch.dict(os.environ, {"SPI_TOKEN_ACCOUNTING_MODE": "byte-bound-v1"}):
            legacy = Model(Mock(), "fake")
        assert sum(costs) <= MINUTE_TOKEN_LIMIT
        assert sum(legacy.reservation(b) for b in bodies) > MINUTE_TOKEN_LIMIT
        s = self.store
        for i, cost in enumerate(costs):
            now = 100 + i * 2
            r = cast("int", s.reserve_llm(cost, now=now))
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
        r = cast("int", s.reserve_llm(costs[0], now=162))
        s.finish_llm(r, actual=30000, now=163)
        with Store(s.path).db() as db:
            assert (
                db.execute("select tokens from llm_admission where id=?", (r,)).fetchone()[0]
                == MINUTE_TOKEN_LIMIT
            )
        with pytest.raises(Failure):
            Store(s.path).reserve_llm(1, now=223.999)
        Store(s.path).reserve_llm(1, now=224)

    def test_actual_call_uses_shared_admission(self) -> None:
        """Real calls share one durable admission store across instances."""
        h = Mock()
        h.request.return_value = {
            "choices": [{"message": {"content": json.dumps(GOOD)}}],
            "usage": {"total_tokens": 50},
        }
        m = Model(h, "fake", store=self.store)
        for _ in range(LEGACY_REVIEW_CALLS):
            assert m.call("test", {}, MATCH_SCHEMA, time.monotonic() + 20) == GOOD
        with pytest.raises(Failure):
            Model(h, "fake", store=Store(self.store.path)).call(
                "test", {}, MATCH_SCHEMA, time.monotonic() + 20
            )
        assert h.request.call_count == LEGACY_REVIEW_CALLS

    def test_all120_and_oversized_single_excerpt(self) -> None:
        """All 120 issues are reviewed once, oversized excerpts never land."""
        issues = [
            {"number": i, "body": "a" * 6000, "recent_comments": ["b" * 1200] * 3}
            for i in range(120)
        ]
        m = cast("InstrumentedModel", Model(Mock(), "fake", store=self.store))
        seen: list[object] = []
        saved: list[object] = []

        def call(
            task: str,
            data: object,
            schema: dict[str, object],
            _deadline: float,
        ) -> object:
            """Accept any bounded request and record the reviewed issue numbers."""
            assert m.reservation(m.payload(task, data, schema)) <= MINUTE_TOKEN_LIMIT
            batch = cast("list[dict[str, object]]", cast("dict[str, object]", data)["open_issues"])
            assert len(batch) <= ISSUES_PER_BATCH
            seen.extend(x["number"] for x in batch)
            return dict(GOOD)

        m.call = Mock(side_effect=call)
        result = m.match(f.event(), issues, on_progress=saved.append)
        assert seen == list(range(120))
        assert cast("list[object]", result["reviewed_numbers"]) == seen
        assert len(saved) > PROGRESS_MIN_EVENTS
        seen.clear()
        m.match(f.event(), issues, progress=saved[-1])
        assert seen == []

    def test_legacy_partition_not_reinterpreted(self) -> None:
        """Unbound legacy partitions are reviewed again, three calls total.

        The legacy proof itself is reviewed again after re-partitioning.
        """
        issues = [{"number": i} for i in range(25)]
        progress = {"signature": digest(issues), "decisions": [GOOD]}
        m = cast("InstrumentedModel", Model(Mock(), "fake", store=self.store))
        m.call = Mock(return_value=GOOD)
        saved: list[object] = []
        m.match(f.event(), issues, progress=progress, on_progress=saved.append)
        last = cast("dict[str, object]", saved[-1])
        reviews = cast("list[dict[str, object]]", last["reviews"])
        assert cast("list[object]", reviews[0]["ids"]) == list(range(ISSUES_PER_BATCH))
        assert m.call.call_count == LEGACY_REVIEW_CALLS

    def test_reset_delay_not_claim_backoff(self) -> None:
        """Admission reset delays do not become job-failure-budget backoff.

        Uses the actual installed 1.105.1 text estimator and reconciliation
        semantics: pre-call checks current + raw chars//4 + explicit cap >
        limit; success settles actual-reserved, errors without usage refund
        fully. Floor-dominant raw whitespace survives trimming: two such
        requests cannot overlap the local minute even when proxy refunds
        to 1.
        """
        key = cast("str", self.store.enqueue(f.event())["job_id"])
        for _ in range(20):
            self.store.fail(key, "LLM_ADMISSION_DEFERRED", retry_after=60)
        job = self.store.get(key)
        assert job["state"] == "retry"
        assert (
            RESET_DELAY_LOWER_BOUND
            <= (cast("int", job["available"]) - cast("int", job["updated"]))
            <= RESET_DELAY_UPPER_BOUND
        )
        self.store.fail(key, "LLM_HTTP_401")
        with self.store.db() as c:
            assert c.execute("select failures from job_failure_budget").fetchone()[0] == 1

    def test_final_comparison_resume_and_budget(self) -> None:
        """A deferred pairwise comparison resumes once and pays once more."""
        issues = [{"number": i, "body": "x" * 6000} for i in range(1, 31)]
        m = cast("InstrumentedModel", Model(Mock(), "fake", store=self.store))
        saved: list[object] = []
        calls: list[list[object]] = []

        def choose(
            task: str,
            data: object,
            schema: dict[str, object],
            _deadline: float,
        ) -> object:
            """Pick within the first pair, then defer once budgets confirm."""
            assert m.reservation(m.payload(task, data, schema)) <= MINUTE_TOKEN_LIMIT
            batch = cast("list[dict[str, object]]", cast("dict[str, object]", data)["open_issues"])
            ids = [x["number"] for x in batch]
            calls.append(ids)
            if len(ids) == NOMINEE_PAIR_SIZE and not any(
                "selection" in cast("dict[str, object]", s) for s in saved
            ):
                return {**GOOD, "issue_number": ids[0]}
            if len(ids) == NOMINEE_PAIR_SIZE:
                msg = "LLM_ADMISSION_DEFERRED"
                raise Failure(msg, retry_after=61)
            return {**GOOD, "issue_number": ids[0]}

        m.call = Mock(side_effect=choose)
        with pytest.raises(Failure):
            m.match(f.event(), issues, on_progress=saved.append)
        assert "selection" in cast("dict[str, object]", saved[-1])
        m.call = Mock(
            side_effect=lambda _t, d, _s, _dl: {
                **GOOD,
                "issue_number": cast(
                    "list[dict[str, object]]",
                    cast("dict[str, object]", d)["open_issues"],
                )[0]["number"],
            }
        )
        result = m.match(f.event(), issues, progress=saved[-1])
        assert cast("list[object]", result["reviewed_numbers"]) == list(range(1, 31))
        assert m.call.call_count == 1

    def test_invalid_output_finite_not_hidden_by_admission(self) -> None:
        """Invalid model output is a finite error, never hidden by admission."""
        h = Mock()
        h.request.return_value = {"choices": [{"message": {"content": "bad JSON"}}]}
        m = Model(h, "fake", store=self.store)
        with pytest.raises(Failure) as e:
            m.call("test", {}, MATCH_SCHEMA, time.monotonic() + 30)
        assert e.value.code == "LLM_INVALID_MODEL_SCHEMA"
        assert e.value.code not in LLM_TRANSIENT
        assert h.request.call_count == 1

    def test_numeric_rate_headers_allowlist_and_durable_metadata(self) -> None:
        """Only numeric rate headers are kept, bodies are never persisted."""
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
        assert e.value.retry_after == TOKENS_RESET_SECONDS
        assert e.value.rate_metadata == {
            "tokens_remaining": RATE_REMAINING_TOKENS,
            "tokens_reset": TOKENS_RESET_SECONDS,
            "retry_after": TOKENS_RESET_SECONDS,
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
        assert data["tokens_remaining"] == RATE_REMAINING_TOKENS

    def test_local_proxy_modeled_precheck_and_settlement(self) -> None:
        """Modeled proxy costs bound raw prechecks and settle to actuals."""
        if os.environ.get("SPI_TOKEN_ACCOUNTING_MODE") != "local-qwen-v1":
            return
        m = Model(Mock(), "fake", store=self.store)
        proxy_current = 0
        for i in range(3):
            body = m.payload("test", {"text": "x" * 16000 + str(i)}, MATCH_SCHEMA)
            cost = cast("_TokenCounter", m.counter).reservation(body)
            messages = cast("list[dict[str, object]]", body["messages"])
            proxy = sum(len(cast("str", x["content"])) for x in messages) // 4 + cast(
                "int", body["max_tokens"]
            )
            assert cost >= proxy
            assert proxy_current + proxy <= MINUTE_TOKEN_LIMIT
            r = cast("int", self.store.reserve_llm(cost, now=100 + i * 2))
            proxy_current += proxy
            actual = proxy if i == 0 else 1
            proxy_current += actual - proxy
            self.store.finish_llm(r, actual=actual, now=101 + i * 2)
        body = m.payload("test", {"text": " " * 100000 + "x"}, REPORT_SCHEMA)
        cost = cast("_TokenCounter", m.counter).reservation(body)
        proxy = (
            sum(
                len(cast("str", x["content"]))
                for x in cast("list[dict[str, object]]", body["messages"])
            )
            // 4
            + 2500
        )
        assert cost >= proxy
        r = cast("int", self.store.reserve_llm(cost, now=200))
        self.store.finish_llm(r, actual=1, now=201)
        with pytest.raises(Failure):
            self.store.reserve_llm(cost, now=202)
        self.store.reserve_llm(cost, now=262)

    def test_local_raw_bound_before_http_and_bpe(self) -> None:
        """Storage-floor bodies are rejected before any tokenizer or HTTP call."""
        if os.environ.get("SPI_TOKEN_ACCOUNTING_MODE") != "local-qwen-v1":
            return
        h = Mock()
        m = Model(h, "fake", store=self.store)
        counter = cast("_TokenCounter", m.counter)
        with patch.object(counter, "_tokenizer") as native:
            with pytest.raises(Failure) as e:
                m.call("test", {"text": " " * 600000}, REPORT_SCHEMA, time.monotonic() + 20)
            assert e.value.code == "LLM_REQUEST_TOO_LARGE"
            native.encode.assert_not_called()
        h.request.assert_not_called()
