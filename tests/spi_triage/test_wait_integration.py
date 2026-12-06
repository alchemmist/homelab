"""Integrated worker/Store protocol tests, fake clock + fake model only."""

import json
import tempfile
import time
import unittest
from typing import cast, override
from unittest.mock import Mock, patch

import pytest
import test_triage as f
from core import MATCH_SCHEMA, Failure, Store, digest
from integrations import REQUEST_DEADLINE, Model
from service import Engine

SECOND_MATCH_DEFERRAL = 2
OWNED_ANALYSIS_GRACE_SECONDS = 180
ANALYZE_STAGE = 2
LEGACY_RESERVATION_SECONDS = 1700
BUSY_RENEW_TIMEOUT_SECONDS = 1800


class IntegrationTests(unittest.TestCase):
    """Integration tests for wait and admission flow."""

    @override
    def setUp(self) -> None:
        """Create the wait integration fixture."""
        self.now = 1000
        self.clock = patch("time.time", lambda: self.now)
        self.clock.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name + "/db", minute_token_limit=60000)
        self.github = Mock()
        self.github.snapshot.return_value = []
        self.github.open_signature.return_value = digest([])
        self.github.request.return_value = {"number": 7}
        self.model = Mock()
        self.model.match.return_value = {"candidates": []}
        self.model.analyze.return_value = f.report()
        self.evidence = Mock()
        self.evidence.collect.return_value = {"missing": ["logs"]}
        self.engine = Engine(self.store, self.github, self.model, self.evidence, write=True)
        self.key = str(self.store.enqueue(f.event())["job_id"])
        self.identity: dict[str, object] = {
            "execution_id": "1234",
            "workflow_revision": "durable-v1",
        }
        self.data = self.engine.claim(self.identity)

    @override
    def tearDown(self) -> None:
        """Stop the wait integration clock."""
        self.clock.stop()
        self.tmp.cleanup()

    def test_consecutive_deferrals_same_execution_then_published(self) -> None:
        """Verify repeated deferrals still publish under the same execution."""
        self.model.match.side_effect = [
            Failure("LLM_ADMISSION_DEFERRED", 61),
            Failure("LLM_ADMISSION_DEFERRED", 180),
            {"candidates": []},
        ]
        original = self.data
        for _ in range(2):
            sent = self.data
            self.data = self.engine.run_v1("match", sent)
            assert self.data["status"] == "deferred"
            assert self.data["execution_id"] == "1234"
            assert self.store.get(self.key)["stage"] == 0
            self.evidence.collect.assert_not_called()
            assert not self.engine.lock.locked()
            calls = self.model.match.call_count
            assert self.engine.run_v1("match", sent) == self.data
            assert self.model.match.call_count == calls
            assert self.store.claim() == {"job_id": ""}
            self.store = Store(self.store.path, minute_token_limit=60000)
            self.store.recover_on_start()
            self.engine.store = self.store
            self.now = cast("int", self.data["due_at"])
        self.data = self.engine.run_v1("match", self.data)
        for stage in ("collect", "analyze", "publish"):
            assert self.data["stage"] == stage
            self.data = self.engine.run_v1(stage, self.data)
            if stage != "publish":
                assert self.data["status"] != "complete"
        assert self.data["status"] == "complete"
        assert self.data["outcome"] == "complete"
        assert self.github.request.call_count == 1
        assert self.store.get(self.key)["attempts"] == 1
        with self.store.db() as c:
            assert c.execute("select count(*) from job_failure_budget").fetchone()[0] == 0
        with pytest.raises(Failure):
            self.engine.run_v1("match", original)

    def test_finite_reference_error_retained_no_rewait(self) -> None:
        """Verify finite reference errors are retained without re-waiting."""
        self.data = self.engine.run_v1("match", self.data)
        self.data = self.engine.run_v1("collect", self.data)
        self.model.analyze.side_effect = Failure("LLM_INVALID_EVIDENCE_REFERENCE")
        with pytest.raises(Failure, match="LLM_INVALID_EVIDENCE_REFERENCE"):
            self.engine.run_v1("analyze", self.data)
        job = self.store.get(self.key)
        assert job["state"] == "retry"
        assert job["stage"] == ANALYZE_STAGE
        with self.store.db() as c:
            assert c.execute("select failures from job_failure_budget").fetchone()[0] == 1
        with pytest.raises(Failure):
            self.engine.claim(self.identity)
        self.github.request.assert_not_called()

    def test_early_wrong_stale_resume_and_legacy_cannot_bypass(self) -> None:
        """Verify early, wrong, stale resumes and legacy paths cannot bypass."""
        self.model.match.side_effect = Failure("LLM_ADMISSION_DEFERRED", 61)
        waiting = self.engine.run_v1("match", self.data)
        for bad in (
            {**waiting, "fence": "0" * 64},
            {**waiting, "workflow_revision": "wrong"},
            waiting,
        ):
            with pytest.raises(Failure):
                self.engine.run_v1("match", bad)
        with pytest.raises(Failure):
            self.engine.run("match", self.key)
        assert self.model.match.call_count == 1
        assert self.engine.claim(self.identity)["fence"] == waiting["fence"]
        for identifier in ("0", "-1", "\uff11" + "\uff12", "01", True, "9" * 33):
            with pytest.raises(Failure):
                self.engine.claim({**self.identity, "execution_id": identifier})

    def test_cancelled_wait_expiry_reclaims_progress_fences_old_execution(self) -> None:
        """Verify wait expiry reclaims progress and fences old executions."""
        self.data = self.engine.run_v1("match", self.data)
        self.data = self.engine.run_v1("collect", self.data)
        self.model.analyze.side_effect = Failure("LLM_ADMISSION_DEFERRED", 61)
        waiting = self.engine.run_v1("analyze", self.data)
        self.now = cast("int", waiting["due_at"]) + OWNED_ANALYSIS_GRACE_SECONDS
        fresh = self.engine.claim({**self.identity, "execution_id": "1235"})
        assert fresh["job_id"] == self.key
        assert fresh["stage"] == "analyze"
        with pytest.raises(Failure):
            self.engine.run_v1("analyze", waiting)
        with pytest.raises(Failure):
            self.engine.claim(self.identity)
        result = self.store.get(self.key)["result"]
        assert isinstance(result, dict)
        assert "evidence" in result

    def test_owned_completion_priority_analysis_due_and_publish_ready(self) -> None:
        """Verify owned completion priority, due analysis and publishing."""
        a = self.engine.run_v1("match", self.data)
        a = self.engine.run_v1("collect", a)
        # A pre-upgrade cohort can contain multiple owners. Seed B explicitly;
        # new admissions must no longer create that backlog during A's Wait.
        self.engine.lock.acquire()
        try:
            a = self.engine.run_v1("analyze", a)
        finally:
            self.engine.lock.release()
        key = str(self.store.enqueue(f.event(start="2026-11-03T14:00:00Z"))["job_id"])
        with self.store.db() as c:
            c.execute(
                "UPDATE jobs SET state='processing',lease=0,updated=? WHERE id=?",
                (self.now, key),
            )
        self.store.owners.bind(key, "4000", "durable-v1", "match", self.now)
        with self.store.db() as c:
            c.execute(
                "UPDATE workflow_wait_owner SET phase='ready',expires=? WHERE job_id=?",
                (self.now + 180, key),
            )
            b = self.store.owners.envelope(
                c.execute("SELECT * FROM workflow_wait_owner WHERE job_id=?", (key,)).fetchone()
            )
        assert b["stage"] == "match"
        self.now = cast("int", a["due_at"])
        self.model.analyze.side_effect = Failure("LLM_ADMISSION_DEFERRED", 61)
        a = self.engine.run_v1("analyze", a)
        # Protect the short known analysis slot even before its due time.
        b = self.engine.run_v1("match", b)
        assert b["status"] == "deferred"
        assert self.model.match.call_count == 1
        self.now = max(cast("int", a["due_at"]), cast("int", b["due_at"]))
        old = b
        b = self.engine.run_v1("match", b)  # Low stage arrives before analysis wake.
        assert b["code"] == "WORKER_ADMISSION_DEFERRED"
        assert self.engine.run_v1("match", old) == b
        assert self.model.match.call_count == 1
        self.model.analyze.side_effect = None
        a = self.engine.run_v1("analyze", a)
        assert a["stage"] == "publish"
        self.now = cast("int", b["due_at"])
        b = self.engine.run_v1("match", b)
        assert b["status"] == "deferred"  # Ready publish also wins.
        assert self.model.match.call_count == 1
        a = self.engine.run_v1("publish", a)
        assert a["status"] == "complete"
        self.now = cast("int", b["due_at"])
        b = self.engine.run_v1("match", b)
        assert b["stage"] == "collect"
        assert self.model.match.call_count == SECOND_MATCH_DEFERRAL

    def test_priority_hold_is_bounded_and_rejects_invalid_higher_owner(self) -> None:
        """Verify priority holds stay bounded and reject invalid owners."""
        a = self.engine.run_v1("match", self.data)
        a = self.engine.run_v1("collect", a)
        self.model.analyze.side_effect = Failure("LLM_ADMISSION_DEFERRED", 180)
        a = self.engine.run_v1("analyze", a)
        with self.store.db() as c:
            assert (
                self.store.owned_priority_until(c, 0, self.now) == 0
            )  # Far future is not a reservation.
            due = cast("float", a["due_at"])
            assert self.store.owned_priority_until(c, 0, due) > due
            c.execute(
                "update workflow_wait_owner set revision='foreign' where job_id=?",
                (self.key,),
            )
            assert self.store.owned_priority_until(c, 0, due) == 0
            c.execute(
                "update workflow_wait_owner set revision='durable-v1' where job_id=?",
                (self.key,),
            )
            c.execute("update jobs set stage=1 where id=?", (self.key,))
            assert self.store.owned_priority_until(c, 0, due) == 0
            c.execute("update jobs set stage=2 where id=?", (self.key,))
            expiry = cast("float", a["due_at"]) + OWNED_ANALYSIS_GRACE_SECONDS
            self.store.reconcile_owners(c, expiry)
            assert self.store.owned_priority_until(c, 0, expiry) == 0
        assert self.store.get(self.key)["state"] == "retry"

    def test_fresh_queued_match_waits_for_short_owned_analysis_slot(self) -> None:
        """Verify fresh matches wait for a short owned analysis slot."""
        a = self.engine.run_v1("match", self.data)
        a = self.engine.run_v1("collect", a)
        self.model.analyze.side_effect = Failure("LLM_ADMISSION_DEFERRED", 61)
        a = self.engine.run_v1("analyze", a)
        key = str(self.store.enqueue(f.event(start="2026-11-03T14:00:00Z"))["job_id"])
        empty = self.engine.claim({**self.identity, "execution_id": "4000"})
        assert empty["status"] == "empty"
        assert self.store.get(key)["state"] == "queued"
        token, deadline = self.store.reserve_dispatch(self.now)
        assert token is None
        assert deadline == cast("int", a["due_at"]) + OWNED_ANALYSIS_GRACE_SECONDS
        self.now = cast("int", a["due_at"]) + OWNED_ANALYSIS_GRACE_SECONDS
        next_job = self.engine.claim({**self.identity, "execution_id": "4001"})
        assert next_job["job_id"] == self.key
        assert next_job["stage"] == "analyze"

    def test_fresh_v1_claim_acks_dispatch_replay_does_not_erase_new_wake(self) -> None:
        """Verify dispatch replay does not erase a new wake."""
        data = self.data
        for stage in ("match", "collect", "analyze", "publish"):
            data = self.engine.run_v1(stage, data)
        assert data["status"] == "complete"
        saved = None
        for i in range(8):
            self.store.enqueue(f.event(start=f"2026-11-03T14:{i:02d}:00Z"))
            token, _ = self.store.reserve_dispatch(self.now)
            assert token is not None
            assert self.store.dispatch_status()["attempts"] == 1
            identity = {**self.identity, "execution_id": str(2000 + i)}
            data = self.engine.claim(identity)
            assert self.store.dispatch_status()["attempts"] == 0
            for stage in ("match", "collect", "analyze", "publish"):
                data = self.engine.run_v1(stage, data)
            assert data["status"] == "complete"
            saved = identity
        self.store.enqueue(f.event(start="2026-11-03T15:00:00Z"))
        token, _ = self.store.reserve_dispatch(self.now)
        assert token is not None
        self.engine.claim(saved)  # Duplicate old workflow must not ACK this wake.
        assert self.store.dispatch_status()["attempts"] == 1
        data = self.engine.claim({**self.identity, "execution_id": "3000"})
        assert self.store.dispatch_status()["attempts"] == 0
        # A fresh empty callback also acknowledges once; its replay never does.
        with self.store.db() as c:
            c.execute("INSERT INTO dispatch VALUES(1,'fixture',?,4)", (self.now + 30,))
        empty_id = {**self.identity, "execution_id": "3001"}
        assert self.engine.claim(empty_id)["status"] == "empty"
        assert self.store.dispatch_status()["attempts"] == 0
        with self.store.db() as c:
            c.execute("INSERT INTO dispatch VALUES(1,'fixture2',?,1)", (self.now + 30,))
        assert self.engine.claim(empty_id)["status"] == "empty"
        assert self.store.dispatch_status()["attempts"] == 1

    def test_busy_worker_30min_renews_wait_without_http_queue(self) -> None:
        """Verify a 30-minute busy worker renews waits without HTTP queueing."""
        reservation = self.store.reserve_llm(1, timeout=BUSY_RENEW_TIMEOUT_SECONDS, now=self.now)
        self.engine.lock.acquire()
        try:
            start = self.now
            while self.now - start < BUSY_RENEW_TIMEOUT_SECONDS:
                old = self.data
                self.data = self.engine.run_v1("match", old)
                assert self.data["code"] == "WORKER_ADMISSION_DEFERRED"
                assert self.engine.run_v1("match", old) == self.data
                self.store = Store(self.store.path, minute_token_limit=60000)
                self.store.recover_on_start()
                self.engine.store = self.store
                self.now = cast("int", self.data["due_at"])
            self.model.match.assert_not_called()
            with self.store.db() as c:
                assert c.execute("select count(*) from llm_admission").fetchone()[0] == 1
                assert c.execute("select count(*) from job_failure_budget").fetchone()[0] == 0
            assert self.data["deadline"] == start + 21600
        finally:
            self.engine.lock.release()
        assert reservation is not None
        self.store.finish_llm(reservation, now=self.now)
        result = self.engine.run_v1("match", self.data)
        assert result["stage"] == "collect"

    def test_concurrent_same_claim_and_duplicate_stage_do_not_double_pay(self) -> None:
        """Verify duplicate concurrent claims never double-pay."""
        import concurrent.futures
        import threading

        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(
                pool.map(
                    lambda _: self.store.owners.claim("1234", "durable-v1", self.now),
                    range(2),
                )
            )
        assert results[0] == results[1]
        entered = threading.Event()
        release = threading.Event()

        def model(*_args: object, **_kwargs: object) -> dict[str, object]:
            entered.set()
            assert release.wait(3)
            return {"candidates": []}

        self.model.match.side_effect = model
        other_engine = Engine(Store(self.store.path), self.github, self.model, self.evidence)
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            future = pool.submit(self.engine.run_v1, "match", self.data)
            assert entered.wait(3)
            try:
                with pytest.raises(Failure):
                    other_engine.run_v1("match", self.data)
            finally:
                release.set()
            result = future.result(timeout=3)
        assert self.model.match.call_count == 1
        assert self.engine.run_v1("match", self.data) == result

    def test_running_crash_no_blind_model_replay(self) -> None:
        """Verify running crashes never trigger blind model replays."""
        _, _owner = self.store.owners.begin("match", self.data, self.now)
        restored = Store(self.store.path)
        assert restored.recover_on_start() == 0
        self.now += 1980
        assert restored.claim() == {"job_id": ""}
        assert restored.get(self.key)["state"] == "dead"
        assert restored.get(self.key)["error"] == "WRITE_NEEDS_REVIEW"

    def test_wait_releases_http_lock_but_retains_logical_owner(self) -> None:
        """Verify waits release the HTTP lock but keep the logical owner."""
        self.model.match.side_effect = Failure("LLM_ADMISSION_DEFERRED", 61)
        self.engine.run_v1("match", self.data)
        other = str(self.store.enqueue(f.event(start="2026-11-03T14:00:00Z"))["job_id"])
        claimed = self.engine.claim({**self.identity, "execution_id": "1235"})
        assert claimed["status"] == "empty"
        assert not self.engine.lock.locked()
        assert self.store.get(other)["state"] == "queued"
        assert self.store.get(other)["attempts"] == 0


class ModelTimerTests(unittest.TestCase):
    """Tests for model timer accounting under patching."""

    @patch.dict("os.environ", {"SPI_TOKEN_ACCOUNTING_MODE": "byte-bound-v1"})
    def test_active_reservation_survives_old_661_second_expiry(self) -> None:
        """Verify active reservations survive the old 661-second expiry."""
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp + "/db", minute_token_limit=60000)
            http = Mock()
            model = Model(http, "fake", store=store)
            now = time.time()

            def request(*_args: object, **kwargs: object) -> dict[str, object]:
                timeout = kwargs["timeout"]
                assert isinstance(timeout, (int, float))
                assert timeout > LEGACY_RESERVATION_SECONDS
                with store.db() as c:
                    row = c.execute("select * from llm_admission").fetchone()
                    assert row["expires"] > now + 1800
                with pytest.raises(Failure):
                    store.reserve_llm(1, now=now + 661)
                return {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "issue_number": 0,
                                        "reason": "Distinct cause",
                                        "confidence": "low",
                                    }
                                )
                            }
                        }
                    ]
                }

            http.request.side_effect = request
            REQUEST_DEADLINE.at = time.monotonic() + 1800
            try:
                model.call("test", {}, MATCH_SCHEMA, time.monotonic() + 3600)
            finally:
                del REQUEST_DEADLINE.at
            assert http.request.call_count == 1


if __name__ == "__main__":
    unittest.main()
