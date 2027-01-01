"""Project real normalized ingress into a temporary ledger without delivery."""

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, override
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
from core import Store, normalize
from incident_ledger import metrics, summary

if TYPE_CHECKING:
    from services.spi.backend.incident_recovery import Reading, State, Target, reconcile
else:
    from incident_recovery import Reading, State, Target, reconcile


def probe(target: Target) -> Reading:
    """Simulate a complete fresh probe assessment."""
    return Reading(target, "probe", time.time(), "healthy")


def readiness(target: Target) -> Reading:
    """Simulate an independent fresh readiness assessment."""
    return Reading(target, "readiness", time.time(), "healthy")


def signal(
    key: str, status: str = "firing", severity: str = "warning", target: str = "one"
) -> dict[str, object]:
    """Build a normalized fixture for one alert episode."""
    return normalize(
        {
            "source": "fixture",
            "alert": {
                "fingerprint": key,
                "status": status,
                "startsAt": "2027-01-01T00:00:00Z",
                "labels": {
                    "alertname": "SocratServiceVllmUnavailable",
                    "instance": target,
                    "prometheus": "fixture",
                    "service_id": "vllm",
                    "severity": severity,
                    "pod": key,
                },
                "annotations": {"summary": "private-value"},
            },
        }
    )


class LedgerTests(unittest.TestCase):
    """Check ledger persistence."""

    @override
    def setUp(self) -> None:
        """Create an isolated shadow ledger."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "queue.sqlite"
        self.enterContext(patch.dict(os.environ, SPI_INCIDENT_SHADOW="true", SPI_POSTGRES_URL=""))
        self.store = Store(self.path)

    def test_multi_member_and_late_resolution(self) -> None:
        """Check multi member and late resolution."""
        self.store.enqueue_many([signal("a"), signal("b"), signal("c", target="two")])
        self.store.enqueue(signal("a", "resolved"))
        remaining = 2
        with self.store.read_db() as db:
            assert (
                db.execute("SELECT count(*) FROM shadow_incidents WHERE state='open'").fetchone()[0]
                == remaining
            )
            assert (
                db.execute("SELECT count(*) FROM shadow_members WHERE resolved=0").fetchone()[0]
                == remaining
            )
            assert "private-value" not in str(summary(db))
        self.store.enqueue(signal("b", "resolved"))
        self.store.enqueue(signal("b"))
        with self.store.read_db() as db:
            assert 'socrat_spi_shadow_incidents{priority="P2",state="recovering"} 1' in metrics(db)
            assert db.execute("SELECT count(*) FROM shadow_intents").fetchone()[0] == 0

    def test_concurrent_redelivery_and_restart(self) -> None:
        """Check concurrent redelivery and restart."""
        urgent = signal("urgent", severity="critical")
        deliveries = 12
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(self.store.enqueue, [urgent] * deliveries))
        Store(self.path).enqueue(urgent)
        with self.store.read_db() as db:
            assert db.execute("SELECT count(*) FROM shadow_intents").fetchone()[0] == 1
            assert db.execute("SELECT deliveries FROM jobs").fetchone()[0] == deliveries + 1
            assert db.execute("SELECT count(*) FROM shadow_decisions").fetchone()[0] == 1

    def test_resolved_before_firing(self) -> None:
        """Check resolved before firing."""
        self.store.enqueue_many(
            [signal("late", "resolved", "critical"), signal("late", severity="critical")]
        )
        with self.store.read_db() as db:
            assert summary(db)["items"] == []
            assert db.execute("SELECT count(*) FROM shadow_intents").fetchone()[0] == 0

    def test_rollback_and_pagination(self) -> None:
        """Check rollback and pagination."""
        with patch("incident_ledger.observe", side_effect=sqlite3.DatabaseError()):
            self.store.enqueue(signal("fail"))
        with self.store.read_db() as db:
            assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1
            assert summary(db)["gaps"] == 1
        self.store.enqueue_many([signal(str(i), severity="critical") for i in range(11)])
        with self.store.read_db() as db:
            assert summary(db)["more"]
            assert not summary(db, 10)["more"]
            with pytest.raises(ValueError, match="Invalid incident offset"):
                summary(db, -1)

    def test_disabled_has_no_schema_or_write(self) -> None:
        """Check disabled has no schema or write."""
        with patch.dict(os.environ, SPI_INCIDENT_SHADOW="false"):
            old = Store(self.path.with_name("old.db"))
            old.enqueue(signal("a"))
            assert reconcile(old, probe=probe, readiness=readiness) == 0
            with old.read_db() as db:
                query = (
                    "SELECT 1 FROM information_schema.tables WHERE table_schema=current_schema() "
                    "AND table_name='shadow_incidents'"
                    if old.pg_url
                    else "SELECT 1 FROM sqlite_master WHERE name='shadow_incidents'"
                )
                assert db.execute(query).fetchone() is None

    def pending(self) -> None:
        """Start a recovery from a normal admitted critical event."""
        with patch("time.time", return_value=100):
            self.store.enqueue_many(
                [signal("a", severity="critical"), signal("a", "resolved", "critical")]
            )

    def check(self, at: int) -> int:
        """Run one healthy check at the given receipt and sample time."""
        with patch("time.time", return_value=at):
            return reconcile(self.store, probe=probe, readiness=readiness)

    def test_verified_window_survives_restart_and_closes_once(self) -> None:
        """Require five continuous minutes and preserve the original jobs and open intent."""
        self.pending()
        for at in (101, 161, 221):
            assert self.check(at) == 0
        self.store = Store(self.path)
        for at in (281, 341, 400, 400):
            assert self.check(at) == 0
        with patch("time.time", return_value=401), ThreadPoolExecutor(max_workers=4) as pool:
            counts = pool.map(
                lambda _: reconcile(self.store, probe=probe, readiness=readiness), range(4)
            )
            assert sum(counts) == 1
        self.store.enqueue(signal("a", severity="critical"))
        assert self.check(501) == 0
        with self.store.read_db() as db:
            assert summary(db)["items"] == []
            assert 'socrat_spi_shadow_incidents{priority="P1",state="resolved"} 1' in metrics(db)
            assert db.execute("SELECT count(*) FROM shadow_intents").fetchone()[0] == 1
            expected_jobs = 2
            assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == expected_jobs
            closes = db.execute(
                "SELECT revision,reason FROM shadow_decisions WHERE action='resolve'"
            ).fetchall()
            assert [tuple(row) for row in closes] == [(3, "verified-recovery")]

    def test_unseen_expired_and_incomplete_members_never_close(self) -> None:
        """Silence, expiry, partial resolutions and spoofed annotations cannot start a window."""
        event = signal("a")
        event.update(
            endsAt="1970-01-01T00:02:00Z", annotations={"healthy": "true", "source": "probe"}
        )
        with patch("time.time", return_value=100):
            self.store.enqueue_many([event, signal("b"), signal("b", "resolved")])
        for at in range(50000, 50400, 60):
            assert self.check(at) == 0
        with patch("time.time", return_value=50500), self.store.read_db() as db:
            lines = metrics(db)
            assert "socrat_spi_shadow_expired_members 1" in lines
            assert "socrat_spi_shadow_unseen_members 1" in lines
            assert "socrat_spi_shadow_oldest_active_seconds 50400" in lines
            assert 'socrat_spi_shadow_incidents{priority="P2",state="open"} 1' in lines
            assert "probe" not in str(lines)
        with patch("time.time", return_value=50600):
            self.store.enqueue(event | {"endsAt": "1970-01-02T00:00:00Z"})
            with self.store.read_db() as db:
                assert "socrat_spi_shadow_expired_members 0" in metrics(db)
                assert "socrat_spi_shadow_unseen_members 0" in metrics(db)

    def test_only_complete_independent_checks_advance(self) -> None:
        """Neither two claims from one source nor missing or misbound samples count."""
        self.pending()
        with patch("time.time", return_value=101), self.store.read_db() as db:
            assert 'socrat_spi_shadow_recovery{status="pending"} 1' in metrics(db)

        def timeout(_: Target) -> Reading:
            raise TimeoutError

        with patch("time.time", return_value=130):
            assert reconcile(self.store, probe=probe, readiness=probe) == 0
            assert reconcile(self.store, probe=probe, readiness=timeout) == 0

        def mirror(target: Target) -> Reading:
            return probe(target)

        for at in range(200, 600, 60):
            with patch("time.time", return_value=at):
                assert reconcile(self.store, probe=probe, readiness=mirror) == 0
        wrong = Target("different", 2)
        with patch("time.time", return_value=601):
            assert reconcile(self.store, probe=probe, readiness=lambda _: readiness(wrong)) == 0
        with patch("time.time", return_value=602), self.store.read_db() as db:
            assert 'socrat_spi_shadow_recovery{status="unknown"} 1' in metrics(db)
            assert "socrat_spi_shadow_oldest_recovering_seconds 502" in metrics(db)
        for at in range(610, 910, 60):
            assert self.check(at) == 0
        with patch("time.time", return_value=910):
            assert reconcile(self.store, probe=probe, readiness=lambda _: None) == 0
        for at in range(911, 1211, 60):
            assert self.check(at) == 0

        def broken(_: Target) -> Reading:
            msg = "reader failure"
            raise RuntimeError(msg)

        with (
            patch("time.time", return_value=1211),
            pytest.raises(RuntimeError, match="reader failure"),
        ):
            reconcile(self.store, probe=probe, readiness=broken)
        assert self.check(1212) == 0

    def test_interrupted_telemetry_restarts_the_window(self) -> None:
        """Break a nearly complete window with each nonpositive or invalid observation."""
        self.pending()
        cases: list[tuple[State, float]] = [
            ("firing", 0),
            ("unknown", 0),
            ("expired", 0),
            ("unseen", 0),
            ("healthy", 61),
            ("healthy", -1),
            ("healthy", float("nan")),
        ]
        for idx, (state, age) in enumerate(cases):
            start = 101 + idx * 302
            for at in range(start, start + 300, 60):
                assert self.check(at) == 0
            with patch("time.time", return_value=start + 300):

                def assessment(target: Target, age: float = age, state: State = state) -> Reading:
                    return Reading(target, "readiness", time.time() - age, state)

                assert reconcile(self.store, probe=probe, readiness=assessment) == 0
            assert self.check(start + 301) == 0

    def test_gap_and_failed_projection_require_new_observations(self) -> None:
        """Do not bridge lost telemetry or a failed projection, even with fresh samples."""
        self.pending()
        for at in range(101, 401, 60):
            assert self.check(at) == 0
        with patch("time.time", return_value=402), self.store.read_db() as db:
            assert 'socrat_spi_shadow_recovery{status="stale"} 1' in metrics(db)
        for at in range(402, 702, 60):
            assert self.check(at) == 0
        with (
            patch("time.time", return_value=700),
            patch("incident_ledger.observe", side_effect=sqlite3.DatabaseError()),
        ):
            self.store.enqueue(signal("lost"))
        for at in range(702, 1002, 60):
            assert self.check(at) == 0
        assert self.check(1002) == 1

    def test_refire_during_check_fences_results(self) -> None:
        """A new member arriving during collection reopens the scope before verification."""
        with patch("time.time", return_value=100):
            self.store.enqueue_many([signal("a"), signal("a", "resolved")])
        for at in range(101, 401, 60):
            assert self.check(at) == 0

        def refire(target: Target) -> Reading:
            self.store.enqueue(signal("new"))
            return readiness(target)

        with patch("time.time", return_value=401):
            assert reconcile(self.store, probe=probe, readiness=refire) == 0
        with self.store.read_db() as db:
            assert 'socrat_spi_shadow_incidents{priority="P2",state="open"} 1' in metrics(db)
            assert db.execute("SELECT count(*) FROM shadow_incidents").fetchone()[0] == 1
        with patch("time.time", return_value=410):
            self.store.enqueue(signal("new", "resolved"))
        for at in range(411, 711, 60):
            assert self.check(at) == 0
        assert self.check(711) == 1

    def test_receipt_time_cannot_extend_cached_observations(self) -> None:
        """The slower witness must itself span five minutes; a retry is not new evidence."""
        self.pending()
        for at in range(101, 401, 60):
            assert self.check(at) == 0
        with patch("time.time", return_value=401):
            assert (
                reconcile(
                    self.store,
                    probe=probe,
                    readiness=lambda target: Reading(target, "readiness", 341, "healthy"),
                )
                == 0
            )
            with self.store.read_db() as db:
                assert 'socrat_spi_shadow_recovery{status="verifying"} 1' in metrics(db)
            assert self.check(401) == 1
