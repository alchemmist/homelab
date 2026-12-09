"""Tests for SPI operator retry behaviour."""

import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import cast, override

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "operator_retry", ROOT / "scripts/n8n/spi_operator_retry.py"
)
assert spec is not None
assert spec.loader is not None
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def _g(value: object) -> "dict[str, object]":
    """Narrow one manifest value to its mapping."""
    return cast("dict[str, object]", value)


def _l(value: object) -> "list[object]":
    """Narrow one manifest value to its list."""
    return cast("list[object]", value)


ELIGIBLE_JOB_COUNT = 2
CHANGED_JOB_COUNT = 2
AUDIT_ROW_COUNT = 2
OLD_WRITER_LEASE = 999
JOBS_SCHEMA_SQL = (
    "CREATE TABLE jobs(id TEXT PRIMARY KEY,episode TEXT,stage INTEGER,state TEXT,"
    "lease REAL,error TEXT,intent TEXT,available REAL,updated REAL,created REAL,"
    "attempts INTEGER,result TEXT)"
)
AUDIT_SCHEMA_SQL = (
    "CREATE TABLE operator_retry_audit ("
    "nonce TEXT,job_id TEXT,authorization_hash TEXT,pre_row_hash TEXT,"
    "executed_at REAL,reason TEXT,explicit_change TEXT,manifest_digest TEXT,"
    "post_row_hash TEXT,PRIMARY KEY(nonce,job_id))"
)
INJECT_TRIGGER_SQL = (
    "CREATE TRIGGER inject AFTER INSERT ON operator_retry_audit "
    "WHEN NEW.nonce != 'injected' BEGIN "
    "INSERT INTO operator_retry_audit VALUES('injected','x','','',0,'','','',''); END"
)
NO_UPDATE_TRIGGER_SQL = (
    "CREATE TRIGGER operator_retry_audit_no_update BEFORE UPDATE "
    "ON operator_retry_audit BEGIN SELECT 1; END"
)
CORRUPT_POSTHASH_TRIGGER_SQL = (
    "CREATE TRIGGER corrupt AFTER INSERT ON operator_retry_audit BEGIN "
    "UPDATE operator_retry_audit SET post_row_hash='bad'; END"
)
CORRUPT_TARGET_TRIGGER_SQL = (
    "CREATE TRIGGER corrupt AFTER INSERT ON operator_retry_audit BEGIN "
    "UPDATE jobs SET result='unreviewed' WHERE id=NEW.job_id; END"
)
DRIFT_MUTATIONS: dict[str, tuple[str, object]] = {
    "result": ("UPDATE jobs SET result=? WHERE id=?", "unreviewed"),
    "episode": ("UPDATE jobs SET episode=? WHERE id=?", "other"),
    "attempts": ("UPDATE jobs SET attempts=? WHERE id=?", 999),
    "created": ("UPDATE jobs SET created=? WHERE id=?", 99),
}
OTHER_TABLE_SABOTAGE_TRIGGERS = {
    "job_failure_budget": (
        "CREATE TRIGGER sabotage AFTER UPDATE ON jobs BEGIN "
        "UPDATE job_failure_budget SET value=0; END"
    ),
    "snapshot_budget": (
        "CREATE TRIGGER sabotage AFTER UPDATE ON jobs BEGIN UPDATE snapshot_budget SET value=0; END"
    ),
    "cache": ("CREATE TRIGGER sabotage AFTER UPDATE ON jobs BEGIN UPDATE cache SET value=0; END"),
    "ledger": ("CREATE TRIGGER sabotage AFTER UPDATE ON jobs BEGIN UPDATE ledger SET value=0; END"),
    "outbox": ("CREATE TRIGGER sabotage AFTER UPDATE ON jobs BEGIN UPDATE outbox SET value=0; END"),
    "upload_receipts": (
        "CREATE TRIGGER sabotage AFTER UPDATE ON jobs BEGIN UPDATE upload_receipts SET value=0; END"
    ),
}


class RetryTests(unittest.TestCase):
    """Exercise SPI operator retry behaviour in temporary stores."""

    manifest: "dict[str, object] | None"

    @override
    def setUp(self) -> None:
        """Create one reviewed two-job store with audit-free retry targets."""
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "db"
        self.auth = {
            "authorization_text": "Да, все рзрешаю",
            "nonce": m.NONCE,
            "job_ids": list(m.TARGETS),
            "reason": "reviewed two jobs",
            "recorded_at": "2026-11-07T07:30:00+00:00",
            "authorized_message_timestamp": None,
            "supervisor_run_id": "497906c9-c254-4586-9762-e1aa195b8f24",
        }
        with sqlite3.connect(self.path) as c:
            c.execute(JOBS_SCHEMA_SQL)
            for i, (key, error) in enumerate(m.TARGETS.items()):
                c.execute(
                    "INSERT INTO jobs VALUES(?,?,2,'dead',0,?,NULL,1,2,0,7,?)",
                    (key, str(i), error, '{"history":"retained"}'),
                )
            for table in (
                "job_failure_budget",
                "snapshot_budget",
                "cache",
                "ledger",
                "outbox",
                "upload_receipts",
            ):
                c.execute(f"CREATE TABLE {table}(id TEXT,value INTEGER)")
                c.execute(f"INSERT INTO {table} VALUES('original',99)")
        with sqlite3.connect(self.path) as c:
            c.row_factory = sqlite3.Row
            self.manifest = {
                "version": 1,
                "nonce": m.NONCE,
                "original_target_file_sha256": "0" * 64,
                "rows": [dict(r) for r in c.execute("SELECT * FROM jobs ORDER BY id")],
            }
        self.auth["target_manifest_digest"] = m.manifest_digest(self.manifest)

    def test_individual_drift(self) -> None:
        for field, (sql, value) in DRIFT_MUTATIONS.items():
            with self.subTest(field=field):
                assert self.manifest is not None
                row = _g(_l(_g(self.manifest)["rows"])[0])
                original = row[field]
                self.mutate(sql, (value, row["id"]))
                self.reject()
                self.mutate(sql, (original, row["id"]))

    def test_extra_column(self) -> None:
        self.mutate("ALTER TABLE jobs ADD COLUMN extra TEXT")
        self.reject()

    def test_manifest_missing(self) -> None:
        self.manifest = None
        self.reject()

    def test_manifest_tamper(self) -> None:
        assert self.manifest is not None
        _g(_l(_g(self.manifest)["rows"])[0])["result"] = "tampered"
        self.reject()

    def test_manifest_bad_ids(self) -> None:
        assert self.manifest is not None
        _g(_l(_g(self.manifest)["rows"])[0])["id"] = "bad"
        self.reject()

    def test_manifest_digest(self) -> None:
        self.auth["target_manifest_digest"] = "0" * 64
        self.reject()

    def test_audit_trigger_injection(self) -> None:
        self.mutate(AUDIT_SCHEMA_SQL)
        self.mutate(INJECT_TRIGGER_SQL)
        self.reject()

    def test_manifest_malformed(self) -> None:
        self.manifest = {"version": 99}
        self.reject()

    def test_audit_schema_tamper(self) -> None:
        self.mutate("CREATE TABLE operator_retry_audit (nonce TEXT,job_id TEXT)")
        self.mutate(NO_UPDATE_TRIGGER_SQL)
        self.reject()

    def test_audit_posthash_tamper(self) -> None:
        self.mutate(AUDIT_SCHEMA_SQL)
        self.mutate(CORRUPT_POSTHASH_TRIGGER_SQL)
        self.reject()

    def test_final_bound_target_recheck(self) -> None:
        self.mutate(AUDIT_SCHEMA_SQL)
        self.mutate(CORRUPT_TARGET_TRIGGER_SQL)
        self.reject()

    def rows(self) -> list[str]:
        with sqlite3.connect(self.path) as c:
            return list(c.iterdump())

    def mutate(self, sql: str, args: tuple[object, ...] = ()) -> None:
        """Apply one reviewed mutation to the temporary store."""
        with sqlite3.connect(self.path) as c:
            c.execute(sql, args)

    def reject(self) -> None:
        """Require retry to reject the mutated store without changing any row."""
        before = self.rows()
        with pytest.raises((ValueError, sqlite3.DatabaseError)):
            m.retry(self.path, self.auth, execute=True, manifest=self.manifest)
        assert before == self.rows()

    def test_dry_run(self) -> None:
        before = self.rows()
        assert (
            m.retry(self.path, self.auth, manifest=self.manifest)["eligible"] == ELIGIBLE_JOB_COUNT
        )
        assert before == self.rows()

    def test_execute_preserves_counters_and_other_tables(self) -> None:
        with sqlite3.connect(self.path) as c:
            c.row_factory = sqlite3.Row
            before = m.table_hashes(c)
        assert (
            m.retry(self.path, self.auth, execute=True, manifest=self.manifest)["changed"]
            == CHANGED_JOB_COUNT
        )
        with sqlite3.connect(self.path) as c:
            c.row_factory = sqlite3.Row
            after = m.table_hashes(c)
            for key in before:
                if key != "jobs":
                    assert before[key] == after[key]
            assert [
                tuple(x) for x in c.execute("SELECT state,attempts,created,result FROM jobs")
            ] == [("retry", 7, 0.0, '{"history":"retained"}')] * 2
            assert (
                c.execute("SELECT count(*) FROM operator_retry_audit").fetchone()[0]
                == AUDIT_ROW_COUNT
            )
            with pytest.raises(sqlite3.DatabaseError):
                c.execute("DELETE FROM operator_retry_audit")

    def test_nonce_survives_redeath_restart(self) -> None:
        m.retry(self.path, self.auth, execute=True, manifest=self.manifest)
        self.mutate("UPDATE jobs SET state='dead'")
        self.reject()

    def test_wrong_id(self) -> None:
        self.auth["job_ids"][0] = "a" * 64
        self.reject()

    def test_wrong_auth(self) -> None:
        self.auth["authorization_text"] = "yes"
        self.reject()

    def test_lease(self) -> None:
        self.mutate("UPDATE jobs SET lease=1")
        self.reject()

    def test_intent(self) -> None:
        self.mutate("UPDATE jobs SET intent='publication'")
        self.reject()

    def test_stage(self) -> None:
        self.mutate("UPDATE jobs SET stage=1")
        self.reject()

    def test_error(self) -> None:
        self.mutate("UPDATE jobs SET error='unexpected'")
        self.reject()

    def test_completed(self) -> None:
        self.mutate("UPDATE jobs SET state='complete'")
        self.reject()

    def test_full64_collision(self) -> None:
        key = next(iter(m.TARGETS))
        self.mutate("UPDATE jobs SET id=? WHERE id=?", (key[:12] + "f" * 52, key))
        self.reject()

    def test_trigger_other_row_rollback(self) -> None:
        self.mutate(
            "CREATE TRIGGER sabotage AFTER UPDATE ON jobs BEGIN UPDATE ledger SET value=0; END"
        )
        self.reject()

    def test_every_other_table_trigger_mutation_rolls_back(self) -> None:
        for table, sabotage in OTHER_TABLE_SABOTAGE_TRIGGERS.items():
            with self.subTest(table=table):
                self.mutate(sabotage)
                self.reject()
                self.mutate("DROP TRIGGER sabotage")

    def test_nonselected_row_mutation_rolls_back(self) -> None:
        self.mutate(
            "INSERT INTO jobs(id,episode,state,result) VALUES('other','other','dead','retained')"
        )
        self.mutate(
            "CREATE TRIGGER sabotage AFTER UPDATE ON jobs WHEN NEW.id!='other' "
            "BEGIN UPDATE jobs SET result='changed' WHERE id='other'; END"
        )
        self.reject()

    def test_without_rowid_mutation_rolls_back(self) -> None:
        self.mutate('CREATE TABLE "odd""table"(k TEXT PRIMARY KEY, v TEXT) WITHOUT ROWID')
        self.mutate("INSERT INTO \"odd\"\"table\" VALUES('a','retained')")
        trigger = (
            "CREATE TRIGGER sabotage AFTER UPDATE ON jobs "
            'BEGIN UPDATE "odd""table" SET v=\'changed\'; END'
            ""
        )
        self.mutate(trigger)
        self.reject()

    def test_missing_row_atomic(self) -> None:
        self.mutate("DELETE FROM jobs WHERE id=?", (next(iter(m.TARGETS)),))
        self.reject()


if __name__ == "__main__":
    unittest.main()


class ProductionStoreTests(unittest.TestCase):
    """Check production store reopen and old-writer safety."""

    def test_v3_reopen_three_times_and_old_writer(self) -> None:
        """Verify three v3 reopens and old-writer audit history survival.

        An old writer touching its own leased row cannot
        erase audit history.
        """
        import sys

        sys.path.insert(0, str(ROOT / "charts/spi-triage/files"))
        from core import Store

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "production-schema"
            Store(path)
            with sqlite3.connect(path) as c:
                for i, (key, error) in enumerate(m.TARGETS.items()):
                    c.execute(
                        "INSERT INTO jobs(id,episode,event,stage,state,created,"
                        "updated,available,error) VALUES(?,?,?,2,'dead',1,2,3,?)",
                        (key, str(i), "{}", error),
                    )
                c.execute(
                    "INSERT INTO jobs(id,episode,event,state,created,updated,available,lease) "
                    "VALUES('old','old','{}','running',1,1,1,999)"
                )
                c.row_factory = sqlite3.Row
                manifest = {
                    "version": 1,
                    "nonce": m.NONCE,
                    "original_target_file_sha256": "0" * 64,
                    "rows": [
                        dict(r)
                        for r in c.execute("SELECT * FROM jobs WHERE state='dead' ORDER BY id")
                    ],
                }
            auth = {
                "authorization_text": "Да, все рзрешаю",
                "nonce": m.NONCE,
                "job_ids": list(m.TARGETS),
                "reason": "synthetic review",
                "recorded_at": "2026-11-07T07:30:00+00:00",
                "authorized_message_timestamp": None,
                "supervisor_run_id": "497906c9-c254-4586-9762-e1aa195b8f24",
                "target_manifest_digest": m.manifest_digest(manifest),
            }
            m.retry(path, auth, execute=True, manifest=manifest)

            def audit() -> "list[object]":
                """Read the immutable audit rows back in one stable order."""
                with sqlite3.connect(path) as c:
                    return list(
                        c.execute("SELECT * FROM operator_retry_audit ORDER BY job_id").fetchall()
                    )

            original = audit()
            for _ in range(3):
                Store(path)
            assert audit() == original
            with sqlite3.connect(path) as c:
                assert (
                    c.execute("SELECT lease FROM jobs WHERE id='old'").fetchone()[0]
                    == OLD_WRITER_LEASE
                )
                c.execute("UPDATE jobs SET result='old writer',lease=0 WHERE id='old'")
            assert audit() == original
