"""Project real normalized ingress into a temporary ledger without delivery."""

import os
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import override
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
from core import Store, normalize
from incident_ledger import metrics, summary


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
            with old.read_db() as db:
                assert (
                    db.execute(
                        "SELECT 1 FROM sqlite_master WHERE name='shadow_incidents'"
                    ).fetchone()
                    is None
                )
