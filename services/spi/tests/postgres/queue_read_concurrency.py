"""Run against a fresh disposable PostgreSQL instance via SPI_TEST_PG_SOCKET."""

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
import pytest
from core import Store


class PostgresQueueReads(unittest.TestCase):
    def test_webhook_ack_does_not_wait_for_dispatch_lock(self) -> None:
        from unittest.mock import patch

        url = "host=" + os.environ["SPI_TEST_PG_SOCKET"] + " dbname=spi_queue_test"
        event = {"event_key": "lock-test", "episode": "lock-test"}
        with patch.dict(os.environ, SPI_POSTGRES_URL=url):
            store = Store(":memory:")
            with store.db():
                receipts = store.enqueue_many([event, event])
                assert [receipt["duplicate"] for receipt in receipts] == [False, True]
            with store.db() as writer:
                assert (
                    writer.execute(
                        "SELECT deliveries FROM jobs WHERE id=?", ("lock-test",)
                    ).fetchone()[0]
                    == 2
                )
                writer.execute("DELETE FROM jobs WHERE id=?", ("lock-test",))

    def test_postgres_reader_does_not_wait_for_writer(self) -> None:
        from unittest.mock import patch

        import psycopg
        from pg_store import SqlTransactionError

        url = "host=" + os.environ["SPI_TEST_PG_SOCKET"] + " dbname=spi_queue_test"
        with patch.dict(os.environ, SPI_POSTGRES_URL=url):
            store = Store(":memory:")
            with store.db() as writer:
                writer.execute(
                    "INSERT INTO dispatch VALUES(1,?,?,?)", ("reserved", 42, 1)
                )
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
