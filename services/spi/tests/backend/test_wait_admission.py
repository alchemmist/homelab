"""Admission regressions: local fixtures only; no inference or network.

The owning wake keeps its slot reserved for
OWNER_RESERVATION_SECONDS, and only the single owning wait
may occupy the WAIT_OWNER_SLOTS_QUERY phases.
"""

import concurrent.futures
import tempfile
import unittest
from typing import cast, override
from unittest.mock import Mock, patch

import test_triage as f
from core import Store, digest
from service import Engine

OWNER_RESERVATION_SECONDS = 180
WAIT_OWNER_SLOTS_QUERY = (
    "SELECT count(*) FROM workflow_wait_owner WHERE phase IN ('ready','waiting','running')"
)


class OwnerAdmissionTests(unittest.TestCase):
    """Owner-side admission regressions over local fakes only."""

    @override
    def setUp(self) -> None:
        """Patch the wall clock and seed one queued job fixture."""
        self.now = 1000
        self.clock = patch("time.time", lambda: self.now)
        self.clock.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name + "/db")
        self.github = Mock()
        self.github.snapshot.return_value = []
        self.github.open_signature.return_value = digest([])
        self.model = Mock()
        self.model.match.return_value = {"candidates": []}
        self.engine = Engine(self.store, self.github, self.model, Mock())
        self.key = self.store.enqueue(f.event())["job_id"]
        self.data = self.engine.claim(self.identity("100"))

    @override
    def tearDown(self) -> None:
        """Restore the wall clock and remove the scratch store."""
        self.clock.stop()
        self.tmp.cleanup()

    @staticmethod
    def identity(execution: str) -> dict[str, object]:
        """Return one dispatcher claim identity for the given execution id."""
        return {"execution_id": execution, "workflow_revision": "durable-v1"}

    def waiting(self) -> dict[str, object]:
        """Hold the engine lock and run the fixture job into its wait."""
        self.engine.lock.acquire()
        try:
            return self.engine.run_v1("match", self.data)
        finally:
            self.engine.lock.release()

    def queued(self) -> str:
        """Enqueue one fresh job and return its durable key."""
        return cast("str", self.store.enqueue(f.event(start="2026-11-03T14:00:00Z"))["job_id"])

    def test_wait_is_not_a_free_slot_for_another_claim(self) -> None:
        """A waiting owner never frees its dispatch slot for other claims."""
        waiting = self.waiting()
        key = self.queued()
        with self.store.db() as c:
            assert c.execute("SELECT lease FROM jobs WHERE id=?", (self.key,)).fetchone()[0] == 0
        assert self.engine.claim(self.identity("101"))["status"] == "empty"
        assert self.store.claim() == {"job_id": ""}
        assert self.store.get(key)["state"] == "queued"
        assert self.store.get(key)["attempts"] == 0
        assert self.engine.claim(self.identity("100"))["fence"] == waiting["fence"]
        self.model.match.assert_not_called()

    def test_dispatch_does_not_launch_empty_callbacks_while_owner_waits(self) -> None:
        """The dispatcher stays quiet while the owning wait is in flight."""
        waiting = self.waiting()
        self.queued()
        token, due = self.store.reserve_dispatch(self.now)
        assert token is None
        assert due == cast("int", waiting["due_at"]) + OWNER_RESERVATION_SECONDS

    def test_concurrent_new_claims_cannot_fill_owner_wait_queue(self) -> None:
        """Concurrent claims cannot occupy the wait owner queue either."""
        self.waiting()
        key = self.queued()
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(
                pool.map(
                    lambda execution: self.engine.claim(self.identity(execution)),
                    ["101", "102"],
                )
            )
        assert [r["status"] for r in results] == ["empty", "empty"]
        assert self.store.get(key)["attempts"] == 0
        with self.store.db() as c:
            assert c.execute(WAIT_OWNER_SLOTS_QUERY).fetchone()[0] == 1

    def test_existing_older_match_owner_wins_even_just_before_wake(self) -> None:
        """A valid older match owner wins even just before its wake.

        A valid pre-upgrade cohort is seeded, not a new claim
        permitted by policy.
        """
        older = self.waiting()
        key = self.queued()
        self.now += 1
        with self.store.db() as c:
            c.execute(
                "UPDATE jobs SET state='processing',lease=0,updated=? WHERE id=?", (self.now, key)
            )
        self.store.owners.bind(key, "101", "durable-v1", "match", self.now)
        with self.store.db() as c:
            c.execute(
                "UPDATE workflow_wait_owner SET phase='ready',expires=? WHERE job_id=?",
                (self.now + OWNER_RESERVATION_SECONDS, key),
            )
            younger = self.store.owners.envelope(
                c.execute("SELECT * FROM workflow_wait_owner WHERE job_id=?", (key,)).fetchone()
            )
        younger = self.engine.run_v1("match", younger)
        assert younger["status"] == "deferred"
        self.model.match.assert_not_called()
        self.now = cast("int", older["due_at"])
        result = self.engine.run_v1("match", older)
        assert result["stage"] == "collect"
        assert self.model.match.call_count == 1
        assert self.store.get(key)["stage"] == 0


if __name__ == "__main__":
    unittest.main()
