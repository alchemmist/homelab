"""Run against a fresh disposable PostgreSQL instance via SPI_TEST_PG_SOCKET."""

import os
import sys
import unittest
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
import pytest

if TYPE_CHECKING:
    from services.spi.backend.core import Store
    from services.spi.backend.queue_admin import QueueAdmin
else:
    from core import Store
    from queue_admin import QueueAdmin

DUPLICATE_RECEIPTS = 2


class PostgresQueueReads(unittest.TestCase):
    """Queue reads against the disposable PostgreSQL instance stay lock-free."""

    def test_webhook_ack_does_not_wait_for_dispatch_lock(self) -> None:
        """Enqueue acks must not queue behind an open dispatch writer."""
        url = "host=" + os.environ["SPI_TEST_PG_SOCKET"] + " dbname=spi_queue_test"
        event: dict[str, object] = {"event_key": "lock-test", "episode": "lock-test"}
        with patch.dict(os.environ, SPI_POSTGRES_URL=url):
            store = Store(":memory:")
            admin = QueueAdmin(store)
            with store.db():
                receipts = store.enqueue_many([event, event])
                assert [receipt["duplicate"] for receipt in receipts] == [False, True]
            with store.db() as writer:
                assert admin.list({"limit": 10})["total"] == 1
                assert admin.list({"sort": "alert"})["total"] == 1
                assert (
                    writer.execute(
                        "SELECT deliveries FROM jobs WHERE id=?", ("lock-test",)
                    ).fetchone()[0]
                    == DUPLICATE_RECEIPTS
                )
                writer.execute("DELETE FROM jobs WHERE id=?", ("lock-test",))

    def test_postgres_reader_does_not_wait_for_writer(self) -> None:
        """A read-only reader must fail fast instead of waiting for the writer."""
        import psycopg

        if TYPE_CHECKING:
            from services.spi.backend.pg_store import SqlTransactionError
        else:
            from pg_store import SqlTransactionError

        url = "host=" + os.environ["SPI_TEST_PG_SOCKET"] + " dbname=spi_queue_test"
        with patch.dict(os.environ, SPI_POSTGRES_URL=url):
            store = Store(":memory:")
            with store.db() as writer:
                writer.execute("INSERT INTO dispatch VALUES(1,?,?,?)", ("reserved", 42, 1))
                assert store.health()["counts"] == {}
                assert store.dispatch_status()["attempts"] == 0
                with (
                    pytest.raises(SqlTransactionError) as failure,
                    store.read_db() as reader,
                ):
                    reader.execute("DELETE FROM dispatch")
                assert isinstance(failure.value.__cause__, psycopg.errors.ReadOnlySqlTransaction)
            try:
                assert store.dispatch_status()["attempts"] == 1
            finally:
                with store.db() as cleanup:
                    cleanup.execute("DELETE FROM dispatch WHERE singleton=1")


if __name__ == "__main__":
    unittest.main()
