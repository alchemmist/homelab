"""Synthetic clocks/transports only; no live queue or inference.

Wake/expiry windows and fill levels are pinned by these
scheduler tests. Restart retains ledger and policy; a lost
active request expires at the pinned tick.
"""

import tempfile
import unittest
from typing import cast, override
from unittest.mock import Mock, patch

import pytest
import test_triage as f
from core import Failure, Store, digest
from service import Engine

MAX_JITTER_SECONDS = 3
LEDGER_FILL_TOKENS = 29929
ANALYSIS_RESERVE_TOKENS = 28931
MINUTE_TOKEN_LIMIT = 30000
STALE_AGE_SECONDS = 10
CANCELLED_ARRIVALS = 119


class CompletionSchedulerTests(unittest.TestCase):
    """Completion/continuation ordering over a durable scratch Store."""

    @override
    def setUp(self) -> None:
        """Build a fresh scheduler over a scratch store."""
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.s = Store(self.tmp.name + "/db")
        self.now = 100
        self.clock = patch("core.time.time", side_effect=lambda: self.now)
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def add(
        self,
        key: str,
        stage: int = 0,
        state: str = "queued",
        available: int | None = None,
        error: str | None = None,
    ) -> None:
        """Enqueue one event with the given scheduling state."""
        self.s.enqueue({"event_key": key, "episode": key})
        with self.s.db() as c:
            c.execute(
                "UPDATE jobs SET stage=?,state=?,available=?,error=? WHERE id=?",
                (stage, state, self.now if available is None else available, error, key),
            )

    def test_competition_expiry_jitter_publication_and_resume(self) -> None:
        """Competition expiry, jitter, publication and resume all hold."""
        for jitter in range(1, MAX_JITTER_SECONDS + 1):
            with self.subTest(jitter=jitter):
                self.set_competition(jitter)

    def set_competition(self, jitter: int) -> None:
        """Seed the competition outcome for the next scheduler run."""
        with self.s.db() as c:
            c.execute("DELETE FROM jobs")
            c.execute("DELETE FROM llm_admission")
            c.execute("DELETE FROM dispatch")
        self.now = 100
        self.add("older-match")
        e = f.event()
        key = cast("str", self.s.enqueue(e)["job_id"])
        result: dict[str, object] = {
            "match": {"candidates": []},
            "evidence": {},
            "open_signature": digest([]),
        }
        self.s.save(key, 2, result, state="retry")
        reservation = cast("int", self.s.reserve_llm(LEDGER_FILL_TOKENS))
        self.s.finish_llm(reservation)
        with patch("core.random.uniform", return_value=jitter):
            self.s.fail(key, "LLM_ADMISSION_DEFERRED", retry_after=61)
        self.s = Store(self.s.path)
        for t in range(101, 161 + jitter):
            self.now = t
            self.add("arrival-" + str(t))
            assert self.s.claim() == {"job_id": ""}
            assert self.s.reserve_dispatch() == (None, 161 + jitter)
        self.now = 161 + jitter
        assert cast("str", self.s.claim()["job_id"]) == key
        http = Mock()
        http.request.return_value = {"number": 7}
        http.snapshot.return_value = []
        http.open_signature.return_value = digest([])
        model = Mock()

        def analyze(*_args: object) -> object:
            """Spend one bounded analysis reservation and return the report."""
            r = cast("int", self.s.reserve_llm(ANALYSIS_RESERVE_TOKENS))
            self.s.finish_llm(r)
            return f.report()

        model.analyze.side_effect = analyze
        engine = Engine(self.s, http, model, Mock(), write=True)
        engine.run("analyze", key)
        engine.run("publish", key)
        assert self.s.get(key)["state"] == "complete"
        assert http.request.call_count == 1
        assert self.s.claim()["job_id"] == "older-match"

    def test_safe_continuations_unknown_backoff_and_cancelled(self) -> None:
        """Continuations, unknown backoff and cancellations stay safe."""
        self.add("match")
        self.add("analysis", 2, "retry", 3700, "LLM_HTTP_429")
        for i in range(CANCELLED_ARRIVALS):
            self.add("cancelled-" + str(i), 4, "cancelled")
        self.add("collect", 1)
        self.add("write", 3)
        assert self.s.claim()["job_id"] == "write"
        self.s.save("write", 4, {}, state="complete")
        assert self.s.claim()["job_id"] == "collect"
        self.s.save("collect", 4, {}, state="complete")
        assert self.s.claim()["job_id"] == "match"

    def test_stale_unbounded_deadline_does_not_hold(self) -> None:
        """A stale unbounded deadline never holds the queue."""
        self.add("match")
        self.add("analysis", 2, "retry", 4000, "LLM_ADMISSION_DEFERRED")
        self.s.reserve_llm(MINUTE_TOKEN_LIMIT, timeout=4000)
        assert self.s.claim()["job_id"] == "match"

    def test_due_analysis_priority_and_safe_write_during_hold(self) -> None:
        """Due analysis has priority while writes proceed safely during holds."""
        self.add("match")
        self.add("analysis", 2, "retry", 164, "LLM_ADMISSION_DEFERRED")
        r = cast("int", self.s.reserve_llm(MINUTE_TOKEN_LIMIT))
        self.s.finish_llm(r)
        self.add("write", 3)
        assert self.s.claim()["job_id"] == "write"
        self.s.save("write", 4, {}, state="complete")
        assert self.s.claim()["job_id"] == ""
        self.now = 164
        assert self.s.claim()["job_id"] == "analysis"

    def test_abandoned_active_ledger_bounded_wake_and_expiry(self) -> None:
        """Abandoned ledgers wake bounded and expire without blocking claims."""
        self.add("match")
        self.add("analysis", 2, "retry", 764, "LLM_ADMISSION_DEFERRED")
        self.s.reserve_llm(MINUTE_TOKEN_LIMIT)
        self.s = Store(self.s.path)
        self.now = 761
        assert self.s.reserve_dispatch() == (None, 764)
        assert self.s.claim()["job_id"] == ""
        self.now = 764
        assert self.s.claim()["job_id"] == "analysis"
        self.s.reserve_llm(ANALYSIS_RESERVE_TOKENS)
        with pytest.raises(Failure):
            self.s.reserve_llm(1)

    def test_stage_ties_and_age_alert_remain_natural(self) -> None:
        """Stage ties and age alerts keep their natural ordering."""
        self.add("old-match")
        self.now = 110
        self.add("z-analysis", 2)
        self.add("a-analysis", 2)
        assert self.s.health()["oldest_pending_seconds"] == STALE_AGE_SECONDS
        assert self.s.claim()["job_id"] == "a-analysis"
        self.s.save("a-analysis", 4, {}, state="complete")
        assert self.s.claim()["job_id"] == "z-analysis"
        assert self.s.health()["oldest_pending_seconds"] == STALE_AGE_SECONDS
