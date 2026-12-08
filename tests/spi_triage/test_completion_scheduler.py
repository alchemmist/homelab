"""Synthetic clocks/transports only; no live queue or inference."""

import tempfile
import unittest
from typing import override
from unittest.mock import Mock, patch

import pytest
import test_triage as f
from core import Failure, Store, digest
from service import Engine


class CompletionSchedulerTests(unittest.TestCase):
    """Tests for the completion scheduler."""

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
                (
                    stage,
                    state,
                    self.now if available is None else available,
                    error,
                    key,
                ),
            )

    def test_competition_expiry_jitter_publication_and_resume(self) -> None:
        """Verify competition expiry, jitter, publication and resume paths."""
        for jitter in (1, 2, 3):
            with self.subTest(jitter=jitter):
                self.set_competition(jitter)

    def set_competition(self, jitter: int) -> None:
        """Seed the competition outcome for the next scheduler run.

        Restarting the store retains ledger and policy.
        """
        with self.s.db() as c:
            c.execute("DELETE FROM jobs")
            c.execute("DELETE FROM llm_admission")
            c.execute("DELETE FROM dispatch")
        self.now = 100
        self.add("older-match")
        e = f.event()
        key = str(self.s.enqueue(e)["job_id"])
        result: dict[str, object] = {
            "match": {"candidates": []},
            "evidence": {},
            "open_signature": digest([]),
        }
        self.s.save(key, 2, result, state="retry")
        reservation = self.s.reserve_llm(29929)
        assert reservation is not None
        self.s.finish_llm(reservation)
        with patch("core._RETRY_JITTER.uniform", return_value=jitter):
            self.s.fail(key, "LLM_ADMISSION_DEFERRED", retry_after=61)
        self.s = Store(self.s.path)
        for t in range(101, 161 + jitter):
            self.now = t
            self.add("arrival-" + str(t))
            assert self.s.claim() == {"job_id": ""}
            assert self.s.reserve_dispatch() == (None, 161 + jitter)
        self.now = 161 + jitter
        assert self.s.claim()["job_id"] == key
        http = Mock()
        http.request.return_value = {"number": 7}
        http.snapshot.return_value = []
        http.open_signature.return_value = digest([])
        model = Mock()

        def analyze(*_args: object) -> object:
            r = self.s.reserve_llm(28931)
            assert r is not None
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
        """Verify continuations, unknowns, backoff and cancellations stay safe."""
        self.add("match")
        self.add("analysis", 2, "retry", 3700, "LLM_HTTP_429")
        for i in range(119):
            self.add("cancelled-" + str(i), 4, "cancelled")
        self.add("collect", 1)
        self.add("write", 3)
        assert self.s.claim()["job_id"] == "write"
        self.s.save("write", 4, {}, state="complete")
        assert self.s.claim()["job_id"] == "collect"
        self.s.save("collect", 4, {}, state="complete")
        assert self.s.claim()["job_id"] == "match"

    def test_stale_unbounded_deadline_does_not_hold(self) -> None:
        """Verify a stale unbounded deadline never holds the queue."""
        self.add("match")
        self.add("analysis", 2, "retry", 4000, "LLM_ADMISSION_DEFERRED")
        self.s.reserve_llm(30000, timeout=4000)
        assert self.s.claim()["job_id"] == "match"

    def test_due_analysis_priority_and_safe_write_during_hold(self) -> None:
        """Verify due-analysis priority and safe writes during a hold."""
        self.add("match")
        self.add("analysis", 2, "retry", 164, "LLM_ADMISSION_DEFERRED")
        r = self.s.reserve_llm(30000)
        assert r is not None
        self.s.finish_llm(r)
        self.add("write", 3)
        assert self.s.claim()["job_id"] == "write"
        self.s.save("write", 4, {}, state="complete")
        assert self.s.claim()["job_id"] == ""
        self.now = 164
        assert self.s.claim()["job_id"] == "analysis"

    def test_abandoned_active_ledger_bounded_wake_and_expiry(self) -> None:
        """Verify abandoned ledgers wake bounded and eventually expire.

        The active request is lost on restart and expires at
        the pinned tick.
        """
        self.add("match")
        self.add("analysis", 2, "retry", 764, "LLM_ADMISSION_DEFERRED")
        self.s.reserve_llm(30000)
        self.s = Store(self.s.path)
        self.now = 761
        assert self.s.reserve_dispatch() == (None, 764)
        assert self.s.claim()["job_id"] == ""
        self.now = 764
        assert self.s.claim()["job_id"] == "analysis"
        self.s.reserve_llm(28931)
        with pytest.raises(Failure):
            self.s.reserve_llm(1)

    def test_stage_ties_and_age_alert_remain_natural(self) -> None:
        """Verify stage ties and age alerts order naturally.

        "old-match" was inserted at now=100, so at now=110 it
        is ten seconds old.
        """
        self.add("old-match")
        self.now = 110
        self.add("z-analysis", 2)
        self.add("a-analysis", 2)
        stale_age_seconds = 10
        assert self.s.health()["oldest_pending_seconds"] == stale_age_seconds
        assert self.s.claim()["job_id"] == "a-analysis"
        self.s.save("a-analysis", 4, {}, state="complete")
        assert self.s.claim()["job_id"] == "z-analysis"
        assert self.s.health()["oldest_pending_seconds"] == stale_age_seconds
