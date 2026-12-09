"""Busy LLM is durable pending work, not an exhausted job or repeated publication.

Module constants pin the reviewed retry-clock semantics: the 429 hint owes two
slow hours (RETRY_HINT_SECONDS), the jitter cap spans one hour at most
(JITTER_FLOOR_SECONDS..JITTER_CEILING_SECONDS) and the absolute retry ceiling
is one day (RETRY_CAP_SECONDS). The transport hint must survive the Failure
round-trip untouched (PRESERVED_HINT_SECONDS, parsed hints stay above
MIN_PARSED_HINT_SECONDS). LAST_RETRY_ATTEMPT, FAILURES_PER_CODE and
DEFERRAL_ROUNDS budget the transient/terminal matrix and the deferral loop.
RESUME_CALLS is the batch checkpoint cycle: one resumed batch plus one fresh
batch.
"""

import json
import time
import unittest
import urllib.error
from collections.abc import Callable
from email.utils import formatdate
from typing import TYPE_CHECKING, cast
from unittest.mock import Mock, patch

import pytest
import test_triage as f
from core import LLM_TRANSIENT, MATCH_SCHEMA, OWNER_CONTEXT, Failure, Store
from integrations import HTTP, Model
from service import Engine

if TYPE_CHECKING:
    from email.message import Message

RETRY_HINT_SECONDS = 7200
JITTER_FLOOR_SECONDS = 3000
JITTER_CEILING_SECONDS = 3600
RETRY_CAP_SECONDS = 86400
PRESERVED_HINT_SECONDS = 91
MIN_PARSED_HINT_SECONDS = 100
LAST_RETRY_ATTEMPT = 7
FAILURES_PER_CODE = 8
DEFERRAL_ROUNDS = 20
ATTEMPTS_AFTER_RESTART = DEFERRAL_ROUNDS + 1
RESUME_CALLS = 2


class DurableRetryTests(unittest.TestCase):
    """Cover durable queue retries across restarts and models.

    The store attribute is declared at class level so the per-round rebinding
    (self.store = Store(path)) stays an attribute assignment rather than a
    method-local definition.
    """

    store: Store

    setUp = f.CoreTests.setUp
    tearDown = f.CoreTests.tearDown

    def test_many_transient_failures_survive_restart_then_complete(self) -> None:
        """A long queue of busy LLM failures completes after many restarts."""
        e = f.event()
        key = cast("str", self.store.enqueue(e)["job_id"])
        for _ in range(DEFERRAL_ROUNDS):
            assert self.store.claim()["job_id"] == key
            self.store.fail(key, "LLM_HTTP_429", retry_after=RETRY_HINT_SECONDS)
            r = self.store.get(key)
            assert r["state"] == "retry"
            assert r["lease"] == 0
            assert cast("int", r["available"]) - cast("int", r["updated"]) >= (RETRY_HINT_SECONDS)
            assert self.store.claim()["job_id"] == ""
            self.store = Store(self.store.path)
            with self.store.db() as c:
                c.execute("update jobs set available=0 where id=?", (key,))
        self.store.claim()
        self.store.save(key, 4, {"done": True}, state="complete")
        assert self.store.get(key)["state"] == "complete"
        assert self.store.get(key)["attempts"] == ATTEMPTS_AFTER_RESTART

    def test_model_route_survives_worker_restarts(self) -> None:
        """The failover model route follows the job across worker restarts."""
        key = cast("str", self.store.enqueue(f.event())["job_id"])
        for expected in ["qwen3.8-27b", "v-deepseek-uc", "qwen3.8-27b"]:
            self.store.claim()
            http = Mock()
            http.request.side_effect = Failure("HTTP_429")
            with (
                patch.dict("os.environ", SPI_LLM_RETRY_MODEL="v-deepseek-uc"),
                patch.object(OWNER_CONTEXT, "binding", (key, "test"), create=True),
                patch.object(self.store, "reserve_llm"),
                patch.object(self.store, "finish_llm"),
                pytest.raises(Failure, match="LLM_HTTP_429"),
            ):
                Model(http, "fake", store=self.store).call(
                    "match", {}, MATCH_SCHEMA, time.monotonic() + 60
                )
            assert http.request.call_args.args[3]["model"] == expected
            self.store.fail(key, "LLM_HTTP_429")
            self.store = Store(self.store.path)
            with self.store.db() as c:
                c.execute("update jobs set available=0 where id=?", (key,))

    def test_permanent_and_ambiguous_errors_still_stop(self) -> None:
        """Terminal codes die fast; transient codes never bypass the budget."""
        for index, code in enumerate(
            ["HTTP_429", "LLM_HTTP_400", "LLM_HTTP_401", "LLM_HTTP_403", "WRITE_NEEDS_REVIEW"]
        ):
            key = cast(
                "str", self.store.enqueue(f.event(start=f"2026-11-03T13:00:{index:02d}Z"))["job_id"]
            )
            with self.store.db() as c:
                c.execute("update jobs set attempts=50 where id=?", (key,))
            for i in range(FAILURES_PER_CODE):
                self.store.fail(key, code)
                expected = (
                    "dead" if code == "WRITE_NEEDS_REVIEW" or i == LAST_RETRY_ATTEMPT else "retry"
                )
                assert self.store.get(key)["state"] == expected
            self.store = Store(self.store.path)
            with self.store.db() as c:
                assert (
                    c.execute(
                        "select failures from job_failure_budget where job_id=?", (key,)
                    ).fetchone()[0]
                    == FAILURES_PER_CODE
                )

    def test_jitter_cap_and_retry_hint_validation(self) -> None:
        """Exponential jitter stays capped and hints are validated."""
        key = cast("str", self.store.enqueue(f.event())["job_id"])
        with self.store.db() as c:
            c.execute("update jobs set attempts=10000 where id=?", (key,))
        self.store.fail(key, "LLM_UPSTREAM_TIMEOUT")
        r = self.store.get(key)
        wait = cast("int", r["available"]) - cast("int", r["updated"])
        assert wait >= JITTER_FLOOR_SECONDS
        assert wait <= JITTER_CEILING_SECONDS
        assert Failure("x", float("nan")).retry_after is None
        assert Failure("x", 999999).retry_after == RETRY_CAP_SECONDS


class ModelRetryTests(unittest.TestCase):
    """Cover transport classification, hint parsing and batch resume."""

    def test_transport_classification_and_hint_preserved(self) -> None:
        """Transient transports keep their Retry-After hint verbatim.

        The retry is a durable queue retry: the transport is attempted once,
        with no busy loop.
        """
        for code in [
            "HTTP_429",
            "HTTP_503",
            "HTTP_504",
            "UPSTREAM_TIMEOUT",
            "UPSTREAM_NETWORK_ERROR",
        ]:
            http = Mock()
            http.request.side_effect = Failure(code, retry_after=PRESERVED_HINT_SECONDS)
            with pytest.raises(Failure) as caught:
                Model(http, "fake", min_interval=0, store=Mock()).call(
                    "test", {}, MATCH_SCHEMA, time.monotonic() + 30
                )
            assert caught.value.code in LLM_TRANSIENT
            assert caught.value.retry_after == PRESERVED_HINT_SECONDS
            assert http.request.call_count == 1

    def test_retry_after_seconds_and_date(self) -> None:
        """Retry-After accepts seconds and HTTP dates, rejects garbage."""
        for value in ["120", formatdate(time.time() + 180, usegmt=True), "invalid", "NaN"]:
            h = HTTP()
            h.opener = Mock()
            h.opener.open.side_effect = urllib.error.HTTPError(
                "http://internal",
                429,
                "busy",
                cast("Message", {"Retry-After": value}),
                None,
            )
            with pytest.raises(Failure) as caught:
                h.request("GET", "http://internal")
            retry_after = caught.value.retry_after
            if value in ["invalid", "NaN"]:
                assert retry_after is None
            else:
                assert retry_after is not None
                assert retry_after > MIN_PARSED_HINT_SECONDS

    def test_batch_checkpoint_resumes_and_changed_snapshot_invalidates(self) -> None:
        """A saved batch resumes once; a changed snapshot rejects the resume."""
        good = {"issue_number": 0, "reason": "Different", "confidence": "low"}
        issues = [{"number": i} for i in range(25)]
        m = Model(Mock(), "fake")
        cast("Mock", m).call = Mock(side_effect=[good, Failure("LLM_HTTP_503")])
        saved: list[dict[str, object]] = []
        with pytest.raises(Failure):
            m.match(
                f.event(), issues, on_progress=lambda p: saved.append(json.loads(json.dumps(p)))
            )
        assert len(cast("list[object]", saved[-1]["reviews"])) == 1
        cast("Mock", m).call = Mock(return_value=good)
        r = m.match(f.event(), issues, progress=saved[-1])
        assert cast("Mock", m.call).call_count == RESUME_CALLS
        assert r["reviewed_numbers"] == list(range(25))
        cast("Mock", m).call.reset_mock()
        m.match(f.event(), [*issues, {"number": 25}], progress=saved[-1])
        assert cast("Mock", m.call).call_count == RESUME_CALLS


class EngineCheckpointTests(unittest.TestCase):
    """Cover engine handling of LLM deferrals and matching checkpoints.

    The store attribute is declared at class level so the per-round rebinding
    (self.store = Store(path)) stays an attribute assignment rather than a
    method-local definition.
    """

    store: Store
    github: Mock
    model: Mock
    engine: Engine

    setUp = f.EngineTests.setUp
    tearDown = f.EngineTests.tearDown

    def test_partial_matching_checkpoint_saved_before_busy_failure(self) -> None:
        """The engine persists the partial matching checkpoint before failing."""

        def matching(
            _event: object,
            _issues: object,
            progress: object = None,
            on_progress: Callable[[object], None] | None = None,
        ) -> None:
            """Emit one partial progress proof, then defer on a busy LLM.

            The engine always submits any prior checkpoint through the
            progress parameter.
            """
            _ = progress
            assert on_progress is not None
            on_progress({"signature": "test", "decisions": []})
            msg = "LLM_HTTP_429"
            raise Failure(msg)

        self.model.match.side_effect = matching
        key = cast("str", self.store.enqueue(f.event())["job_id"])
        self.store.claim()
        with pytest.raises(Failure):
            self.engine.run("match", key)
        r = self.store.get(key)
        result = cast("dict[str, object]", r["result"])
        checkpoint = cast("dict[str, object]", result["match_progress_v3"])
        assert checkpoint["signature"] == "test"
        assert r["state"] == "retry"
        self.github.request.assert_not_called()

    def test_many_llm_deferrals_do_not_exhaust_github_reconciliation(self) -> None:
        """Twenty LLM deferrals never eat into the GitHub failure budget."""
        key = cast("str", self.store.enqueue(f.event())["job_id"])
        self.model.match.side_effect = Failure("LLM_HTTP_429")
        for _ in range(DEFERRAL_ROUNDS):
            self.store.claim()
            with pytest.raises(Failure):
                self.engine.run("match", key)
            assert self.store.get(key)["state"] == "retry"
            with self.store.db() as c:
                c.execute("update jobs set available=0 where id=?", (key,))
        self.model.match.side_effect = None
        self.store.claim()
        for stage in ["match", "collect", "analyze"]:
            self.engine.run(stage, key)
        self.engine.write = True
        self.github.request.side_effect = Failure("UPSTREAM_TIMEOUT")
        with pytest.raises(Failure):
            self.engine.run("publish", key)
        r = self.store.get(key)
        assert r["state"] == "retry"
        assert r["intent"] is not None
        self.store = Store(self.store.path)
        self.engine.store = self.store
        with self.store.db() as c:
            assert (
                c.execute(
                    "select failures from job_failure_budget where job_id=?", (key,)
                ).fetchone()[0]
                == 1
            )
            c.execute("update jobs set available=0 where id=?", (key,))
        self.github.reconcile.return_value = 7
        self.store.claim()
        self.engine.run("publish", key)
        assert self.store.get(key)["state"] == "complete"
        self.github.request.assert_called_once()
