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
                writer.execute("INSERT INTO dispatch VALUES(1,?,?,?)", ("reserved", 42, 1))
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
