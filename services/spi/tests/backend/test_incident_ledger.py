"""Project real normalized ingress into a temporary ledger without delivery."""

import os
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
from core import Store, normalize
from incident_ledger import metrics, summary


def signal(
    key: str, status: str = "firing", severity: str = "warning", target: str = "one"
) -> dict[str, object]:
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
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "queue.sqlite"
        self.enterContext(patch.dict(os.environ, SPI_INCIDENT_SHADOW="true", SPI_POSTGRES_URL=""))
        self.store = Store(self.path)

    def test_multi_member_and_late_resolution(self) -> None:
        self.store.enqueue_many([signal("a"), signal("b"), signal("c", target="two")])
        self.store.enqueue(signal("a", "resolved"))
        with self.store.read_db() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM shadow_incidents WHERE state='open'").fetchone()[
                    0
                ],
                2,
            )
            self.assertEqual(
                db.execute("SELECT count(*) FROM shadow_members WHERE resolved=0").fetchone()[0], 2
            )
            self.assertNotIn("private-value", str(summary(db)))
        self.store.enqueue(signal("b", "resolved"))
        self.store.enqueue(signal("b"))
        with self.store.read_db() as db:
            self.assertIn(
                'socrat_spi_shadow_incidents{priority="P2",state="recovering"} 1', metrics(db)
            )
            self.assertEqual(db.execute("SELECT count(*) FROM shadow_intents").fetchone()[0], 0)

    def test_concurrent_redelivery_and_restart(self) -> None:
        urgent = signal("urgent", severity="critical")
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(self.store.enqueue, [urgent] * 12))
        Store(self.path).enqueue(urgent)
        with self.store.read_db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM shadow_intents").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT deliveries FROM jobs").fetchone()[0], 13)
            self.assertEqual(db.execute("SELECT count(*) FROM shadow_decisions").fetchone()[0], 1)

    def test_resolved_before_firing(self) -> None:
        self.store.enqueue_many(
            [signal("late", "resolved", "critical"), signal("late", severity="critical")]
        )
        with self.store.read_db() as db:
            self.assertEqual(summary(db)["items"], [])
            self.assertEqual(db.execute("SELECT count(*) FROM shadow_intents").fetchone()[0], 0)

    def test_rollback_and_pagination(self) -> None:
        with patch("incident_ledger.observe", side_effect=sqlite3.DatabaseError()):
            self.store.enqueue(signal("fail"))
        with self.store.read_db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0], 1)
            self.assertEqual(summary(db)["gaps"], 1)
        self.store.enqueue_many([signal(str(i), severity="critical") for i in range(11)])
        with self.store.read_db() as db:
            self.assertTrue(summary(db)["more"])
            self.assertFalse(summary(db, 10)["more"])
            with self.assertRaises(ValueError):
                summary(db, -1)

    def test_disabled_has_no_schema_or_write(self) -> None:
        with patch.dict(os.environ, SPI_INCIDENT_SHADOW="false"):
            old = Store(self.path.with_name("old.db"))
            old.enqueue(signal("a"))
            with old.read_db() as db:
                self.assertIsNone(
                    db.execute(
                        "SELECT 1 FROM sqlite_master WHERE name='shadow_incidents'"
                    ).fetchone()
                )
