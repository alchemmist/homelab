"""Queue telemetry must not contend for SQLite's one WAL writer."""

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
import pytest

if TYPE_CHECKING:
    from services.spi.backend.core import Store
else:
    from core import Store


class QueueReadConcurrencyTests(unittest.TestCase):
    """Queue telemetry must not contend for SQLite's one WAL writer."""

    def test_health_reads_during_open_writer(self) -> None:
        """Health reads must answer while one dispatch writer is open."""
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "queue.sqlite")
            with store.db() as writer:
                writer.execute(
                    "INSERT INTO dispatch VALUES(1,?,?,?)", ("reserved", 42, 1)
                )
                assert store.health()["counts"] == {}
                assert store.dispatch_status()["attempts"] == 0
                with (
                    store.read_db() as reader,
                    pytest.raises(sqlite3.OperationalError, match="readonly"),
                ):
                    reader.execute("DELETE FROM dispatch")
            assert store.dispatch_status()["attempts"] == 1

    def test_unowned_backlog_does_not_scan_owner_priority_per_job(self) -> None:
        """The unowned backlog scan must not repeat per-job owner priority lookups."""
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "queue.sqlite")
            with store.db() as c:
                for i in range(100):
                    store._enqueue(c, {"event_key": str(i), "episode": str(i)}, i)
                queries: list[str] = []
                c.set_trace_callback(queries.append)
                first, due = store._schedule(c, 101)
                assert first is not None
                assert (first["id"], due) == ("0", 0)
                assert not any("AS durable_stage" in q for q in queries)


def test_critical_queue_sheds_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ack dropped batches without admitting warnings, stale work or excess jobs."""
    from datetime import UTC, datetime

    monkeypatch.setenv("SPI_BOUNDED_CRITICAL", "true")
    store = Store(tmp_path / "queue.sqlite")
    event: dict[str, object] = {
        "episode": "a",
        "event_key": "a",
        "labels": {"severity": "critical"},
        "startsAt": datetime.now(UTC).isoformat(),
        "status": "firing",
    }
    assert (
        store.enqueue({**event, "labels": {"severity": "warning"}})["dropped"]
        == "policy"
    )
    assert (
        store.enqueue({**event, "startsAt": "2020-01-01T00:00:00Z"})["dropped"]
        == "policy"
    )
    results = store.enqueue_many([{**event, "event_key": str(i)} for i in range(10)])
    assert [r.get("dropped") for r in results] == [None] * 5 + ["capacity"] * 5
    with store.db() as db:
        db.execute("UPDATE jobs SET created=0")
        db.execute("UPDATE jobs SET intent='protected' WHERE id='0'")
    assert store.enqueue(event)["job_id"] == "a"
    assert store.health()["counts"] == {"queued": 2, "cancelled": 4}
