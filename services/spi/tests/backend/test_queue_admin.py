"""Isolated temporary SQLite only. No live cancellation or model requests."""

import hashlib
import json
import sys
import tempfile
import time
import unittest
from collections.abc import Mapping
from email.message import Message
from pathlib import Path
from typing import Protocol, TypedDict, cast, override
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
import pytest
import queue_admin
import test_triage as f
from core import Failure, Store
from queue_admin import QueueAdmin, authorized

# Pinned queue-contract budgets exercised by these tests.
TOKENS_PER_MINUTE_LIMIT = 30000
FAILURE_BUDGET_SPENT = 3
SEEDED_JOB_COUNT = 12
CANCELLED_ARRIVALS = 10
LISTED_JOB_TOTAL = 13
BULK_CANCELLED = 400
BULK_TOTAL_ROWS = 401
BULK_SKIPPED_ROWS = 7
HTTP_BODY_CAP = 512000

# The batch endpoint's own reviewed maximum, read from the loaded admin module.
MAX_CANCEL_BATCH = cast("int", vars(queue_admin)["MAX_CANCEL_BATCH"])


class QueueApi(Protocol):
    """Duck-type of queue_admin.QueueAdmin as the admin HTTP surface."""

    def list(self, data: Mapping[str, object]) -> dict[str, object]:
        """List jobs by the (validated, cursorable) query."""
        ...

    def cancel(self, data: Mapping[str, object]) -> dict[str, object]:
        """Cancel one job when its version expectation still holds."""
        ...

    def cancel_batch(self, data: Mapping[str, object]) -> dict[str, object]:
        """Cancel a bounded batch in one transactional commit."""
        ...


class QueueRow(TypedDict):
    """Minimal queue DTO row: safe fields only, never raw payloads."""

    id: str
    updated: int
    can_cancel: bool
    state: str
    failures: int
    created: int
    stage: int
    attempts: int
    alertname: str
    review_batches: int


class QueuePage(TypedDict):
    """List response page: rows, sorting echo, cursor and totals."""

    items: list[QueueRow]
    sort: str
    direction: str
    next_cursor: object
    total: int
    limits: dict[str, int]


class QueueAdminTests(unittest.TestCase):
    """Admin HTTP contract for the durable job queue."""

    @override
    def setUp(self) -> None:
        """Create an isolated SQLite store and one seeded queued job."""
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / "queue.sqlite")
        self.api: QueueApi = cast("QueueApi", QueueAdmin(self.store))
        self.key: str = cast("str", self.store.enqueue(f.event())["job_id"])

    def page(self) -> QueuePage:
        """Fetch the current list response page."""
        return cast("QueuePage", self.api.list({}))

    def row(self) -> QueueRow:
        """Fetch the minimal DTO for the seeded job."""
        return next(x for x in self.page()["items"] if x["id"] == self.key)

    def test_dedicated_auth_does_not_accept_worker_key_duplicates_or_non_ascii(self) -> None:
        """Queue auth ignores the worker header, non-ASCII, and empty tokens."""
        token = "local-fixture-" * 4
        headers = Message()
        headers["X-Worker-Token"] = token
        assert not authorized(headers, token)
        headers["X-Queue-Token"] = token
        assert authorized(headers, token)
        headers["X-Queue-Token"] = token
        assert not authorized(headers, token)
        other = Message()
        other["X-Queue-Token"] = "несовпадение"
        assert not authorized(other, token)
        assert not authorized(other, "")

    def test_minimal_dto_no_raw_event_result_or_fences(self) -> None:
        """The list DTO exposes safe fields and hides raw event/intent/fences."""
        value = self.row()
        assert value["can_cancel"]
        assert value["state"] == "queued"
        assert value["failures"] == 0
        for field in ("event", "result", "intent", "fence", "request_fence", "response", "episode"):
            assert field not in value
        assert self.page()["limits"]["tokens_per_minute"] == TOKENS_PER_MINUTE_LIMIT

    def test_cancel_preserves_row_checkpoint_budget_and_previous_error_audit(self) -> None:
        """Cancellation keeps the safe checkpoint, budget row, and prior error."""
        with self.store.db() as c:
            c.execute(
                "UPDATE jobs SET state='retry',error='GITHUB_READ_TIMEOUT',result=? WHERE id=?",
                (json.dumps({"safe_checkpoint": "retain"}), self.key),
            )
            c.execute(
                "INSERT INTO job_failure_budget VALUES(?,?)", (self.key, FAILURE_BUDGET_SPENT)
            )
        value = self.row()
        result = self.api.cancel({"job_id": self.key, "expected_updated": value["updated"]})
        assert result["status"] == "cancelled"
        after = self.store.get(self.key)
        assert after["state"] == "cancelled"
        assert after["result"] == {"safe_checkpoint": "retain"}
        with self.store.db() as c:
            spent = c.execute(
                "SELECT failures FROM job_failure_budget WHERE job_id=?", (self.key,)
            ).fetchone()
            assert spent is not None
            assert spent[0] == FAILURE_BUDGET_SPENT
            audit = c.execute("SELECT * FROM queue_operator_actions").fetchone()
            assert audit is not None
            assert audit["previous_error"] == "GITHUB_READ_TIMEOUT"
            assert audit["previous_state"] == "retry"
        assert self.page()["total"] == 0
        assert self.store.enqueue(f.event())["duplicate"]
        assert self.store.get(self.key)["state"] == "cancelled"

    def test_duplicate_cancel_has_one_audit_receipt(self) -> None:
        """Replaying a cancellation is idempotent and writes a single audit row."""
        request = {"job_id": self.key, "expected_updated": self.row()["updated"]}
        self.api.cancel(request)
        assert self.api.cancel(request)["already_applied"]
        with self.store.db() as c:
            assert c.execute("SELECT count(*) FROM queue_operator_actions").fetchone()[0] == 1

    def test_stale_version_rejected_after_claim(self) -> None:
        """A cancellation with a stale version is rejected once the job is claimed."""
        item = self.row()
        self.store.claim()
        with pytest.raises(Failure):
            self.api.cancel({"job_id": self.key, "expected_updated": item["updated"]})
        assert self.store.get(self.key)["state"] == "processing"

    def test_cancel_wins_then_claim_cannot_take_it(self) -> None:
        """A cancelled job is never handed out to a later claim."""
        item = self.row()
        self.api.cancel({"job_id": self.key, "expected_updated": item["updated"]})
        assert not self.store.claim().get("job_id")

    def test_wait_owner_never_cancellable_even_if_job_is_retry(self) -> None:
        """A job with a live wait owner stays non-cancellable even in retry state."""
        self.store.claim()
        owner = self.store.owners.bind(self.key, "123", "durable-v1", "match", time.time())
        self.store.owners.defer(owner, "LLM_ADMISSION_DEFERRED", 61, time.time())
        with self.store.db() as c:
            c.execute("UPDATE jobs SET state='retry' WHERE id=?", (self.key,))
        item = self.row()
        assert not item["can_cancel"]
        with pytest.raises(Failure, match="QUEUE_ITEM_NOT_CANCELLABLE"):
            self.api.cancel({"job_id": self.key, "expected_updated": item["updated"]})

    def test_terminal_and_publication_states_are_not_cancellable(self) -> None:
        """Terminal and publication-held states all reject cancellation."""
        for state, intent, issue, result in [
            ("complete", None, 0, {}),
            ("dead", None, 0, {}),
            ("cancelled", None, 0, {}),
            ("dry_run", None, 0, {}),
            ("retry", "{}", 0, {}),
            ("retry", None, 1, {}),
            ("retry", None, 0, {"primary_publication": {"id": 1}}),
        ]:
            with self.subTest(state=state, intent=intent, issue=issue, result=result):
                with self.store.db() as c:
                    c.execute(
                        "UPDATE jobs SET state=?,intent=?,issue=?,result=? WHERE id=?",
                        (state, intent, issue, json.dumps(result), self.key),
                    )
                current = self.store.get(self.key)
                with pytest.raises(Failure, match="QUEUE_ITEM_NOT_CANCELLABLE"):
                    self.api.cancel({"job_id": self.key, "expected_updated": current["updated"]})

    def test_audit_failure_rolls_back_cancellation(self) -> None:
        """An audit-trigger failure rolls the whole cancellation back."""
        postgres_url = cast("str | None", getattr(self.store, "pg_url", None))
        with self.store.db() as c:
            if postgres_url:
                c.execute(
                    "CREATE FUNCTION refuse() RETURNS trigger LANGUAGE plpgsql "
                    "AS $$ BEGIN RAISE EXCEPTION 'fixture'; END $$"
                )
                c.execute(
                    "CREATE TRIGGER block_operator_audit BEFORE INSERT ON queue_operator_actions "
                    "FOR EACH ROW EXECUTE FUNCTION refuse()"
                )
            else:
                c.execute(
                    "CREATE TRIGGER block_operator_audit BEFORE INSERT ON "
                    "queue_operator_actions BEGIN SELECT RAISE(ABORT,'blocked'); END"
                )
        item = self.row()
        # An aborted audit insert surfaces as a database error mentioning the fixture.
        with pytest.raises(Exception, match=r"blocked|fixture"):
            self.api.cancel({"job_id": self.key, "expected_updated": item["updated"]})
        assert self.store.get(self.key)["state"] == "queued"

    def seed_ordering(self) -> list[str]:
        """Insert a deterministic set of jobs to exercise cursor ordering."""
        keys: list[str] = [self.key]
        for n in range(1, 12):
            value = f.event()
            value["event_key"] = hashlib.sha256(str(n).encode()).hexdigest()
            value["episode"] = value["event_key"]
            keys.append(cast("str", self.store.enqueue(value)["job_id"]))
        with self.store.db() as c:
            for n, key in enumerate(keys):
                event = json.loads(
                    c.execute("SELECT event FROM jobs WHERE id=?", (key,)).fetchone()[0]
                )
                event["labels"]["alertname"] = ["Zulu", "alpha", "Alpha", "Beta"][n % 4]
                c.execute(
                    "UPDATE jobs SET created=?,event=?,stage=?,attempts=?,state=?,result=? "
                    "WHERE id=?",
                    (
                        100 + n // 2,
                        json.dumps(event),
                        n % 4,
                        n % 3,
                        ("queued", "retry", "processing")[n % 3],
                        json.dumps(
                            {"match_progress_v3": {"reviews": [{}] * (n % 4), "snapshot": []}}
                        ),
                        key,
                    ),
                )
                c.execute("INSERT OR REPLACE INTO job_failure_budget VALUES(?,?)", (key, n % 2))
        return keys

    def test_default_oldest_created_not_stage_or_processing_priority(self) -> None:
        """Default listing orders by oldest created, ignoring stage/processing bias."""
        self.seed_ordering()
        rows = self.page()["items"]
        assert [(r["created"], r["id"]) for r in rows] == sorted(
            (r["created"], r["id"]) for r in rows
        )
        assert self.page()["sort"] == "created"
        assert self.page()["direction"] == "asc"

    def test_cursor_all_sorts_directions_exact_ties_and_global_order(self) -> None:
        """The all cursor sorts every direction, breaks ties, and stays globally ordered."""
        self.seed_ordering()
        for sort in ("created", "alert", "state", "progress"):
            for direction in ("asc", "desc"):
                query: dict[str, object] = {"sort": sort, "direction": direction, "limit": 3}
                expected = cast("list[QueueRow]", self.api.list({**query, "limit": 100})["items"])
                seen: list[QueueRow] = []
                for _ in range(10):
                    page = self.api.list(query)
                    seen.extend(cast("list[QueueRow]", page["items"]))
                    if page["next_cursor"] is None:
                        break
                    query["after"] = page["next_cursor"]
                else:
                    self.fail("Cursor failed to terminate")
                assert [r["id"] for r in seen] == [r["id"] for r in expected]
                assert len({r["id"] for r in seen}) == SEEDED_JOB_COUNT
                if sort == "alert":
                    names = [r["alertname"].lower() for r in seen]
                    assert names == sorted(names, reverse=direction == "desc")
                if sort == "state":
                    rank = {"queued": 0, "retry": 1, "processing": 2}
                    order = [(rank[r["state"]], r["stage"], r["created"], r["id"]) for r in seen]
                    assert order == sorted(order, reverse=direction == "desc")
                if sort == "progress":
                    progress_order = [
                        (
                            r["review_batches"] or 0,
                            r["attempts"],
                            r["failures"],
                            r["created"],
                            r["id"],
                        )
                        for r in seen
                    ]
                    assert progress_order == sorted(progress_order, reverse=direction == "desc")

    def test_created_cursor_does_not_skip_after_earlier_cancellation_or_new_arrival(self) -> None:
        """The created cursor neither skips nor repeats after cancellations or arrivals."""
        self.seed_ordering()
        first = cast("QueuePage", self.api.list({"limit": 3}))
        row = first["items"][0]
        self.api.cancel({"job_id": row["id"], "expected_updated": row["updated"]})
        value = f.event()
        value["event_key"] = hashlib.sha256(b"new").hexdigest()
        value["episode"] = value["event_key"]
        new = cast("str", self.store.enqueue(value)["job_id"])
        following = cast(
            "list[QueueRow]", self.api.list({"after": first["next_cursor"], "limit": 100})["items"]
        )
        assert len(following) == CANCELLED_ARRIVALS
        assert len({r["id"] for r in first["items"] + following}) == LISTED_JOB_TOTAL
        assert new in [r["id"] for r in following]

    def test_invalid_cursor_order_values_and_sql_are_rejected(self) -> None:
        """Malformed cursor/order parameters and injection attempts are rejected."""
        self.seed_ordering()
        cursor = cast("QueuePage", self.api.list({"limit": 2}))["next_cursor"]
        if not isinstance(cursor, dict):
            self.fail("fixture cursor is not a token sequence")
        token = cast("dict[str, object]", cursor)
        bad_queries = cast(
            "tuple[dict[str, object], ...]",
            (
                {"sort": "created;DROP TABLE jobs"},
                {"direction": "desc;--"},
                {"after": {**token, "sort": "alert"}},
                {"offset": 1, "after": cursor},
                {"after": {**token, "values": [True, "a" * 64]}},
                {"after": {**token, "values": [float("inf"), "a" * 64]}},
                {"after": {**token, "values": [1, "../"]}},
                {"after": []},
                {"after": {**token, "values": [1]}},
            ),
        )
        for query in bad_queries:
            with self.subTest(query=query), pytest.raises(Failure, match="INVALID_QUEUE_QUERY"):
                self.api.list(query)
        assert self.page()["total"] == SEEDED_JOB_COUNT

    def seed_batch(self, count: int) -> list[dict[str, object]]:
        """Bulk-insert a batch of jobs and return cancel requests for them."""
        event = json.dumps(f.event())
        values = [
            (hashlib.sha256(("batch" + str(n)).encode()).hexdigest(), event) for n in range(count)
        ]
        with self.store.db() as c:
            c.executemany(
                "INSERT INTO jobs(id,episode,event,created,updated,available,result,state) "
                "VALUES(?,? ,?,1,1,1,?, 'queued')",
                [(key, key, event, json.dumps({"safe_checkpoint": key})) for key, event in values],
            )
        return [{"job_id": key, "expected_updated": 1} for key, _ in values]

    def test_bulk_400_one_transaction_preserves_history_and_is_idempotent(self) -> None:
        """A bulk cancel is one transaction, preserves history, and is idempotent."""
        batch = self.seed_batch(BULK_CANCELLED)
        with patch.object(self.store, "db", wraps=self.store.db) as transactions:
            result = self.api.cancel_batch({"items": batch})
        assert transactions.call_count == 1
        cancelled = cast("list[object]", result["cancelled"])
        assert len(cancelled) == BULK_CANCELLED
        assert cast("list[object]", result["skipped"]) == []
        with self.store.db() as c:
            receipts = c.execute("SELECT count(*) FROM queue_operator_actions").fetchone()
            assert receipts is not None
            assert receipts[0] == BULK_CANCELLED
            cancelled_rows = c.execute(
                "SELECT count(*) FROM jobs WHERE state='cancelled' "
                "AND json_extract(result,'$.safe_checkpoint')=id"
            ).fetchone()
            assert cancelled_rows is not None
            assert cancelled_rows[0] == BULK_CANCELLED
            all_rows = c.execute("SELECT count(*) FROM jobs").fetchone()
            assert all_rows is not None
            assert all_rows[0] == BULK_TOTAL_ROWS
        again = self.api.cancel_batch({"items": batch})
        assert len(cast("list[object]", again["already_cancelled"])) == BULK_CANCELLED
        assert cast("list[object]", again["cancelled"]) == []
        with self.store.db() as c:
            receipts = c.execute("SELECT count(*) FROM queue_operator_actions").fetchone()
            assert receipts is not None
            assert receipts[0] == BULK_CANCELLED
        assert self.store.get(self.key)["state"] == "queued"  # unselected arrival untouched

    def test_bulk_skips_changed_owned_and_publication_rows_in_same_commit(self) -> None:
        """Bulk cancel skips changed, owned, and publication rows within one commit."""
        self.store.claim()
        owner = self.store.owners.bind(self.key, "123", "durable-v1", "match", time.time())
        self.store.owners.defer(owner, "LLM_ADMISSION_DEFERRED", 61, time.time())
        batch = self.seed_batch(6)
        with self.store.db() as c:
            c.execute("UPDATE jobs SET updated=2 WHERE id=?", (batch[0]["job_id"],))
            c.execute("UPDATE jobs SET state='processing' WHERE id=?", (batch[1]["job_id"],))
            c.execute("UPDATE jobs SET intent='{}' WHERE id=?", (batch[2]["job_id"],))
            c.execute(
                "UPDATE jobs SET result=? WHERE id=?",
                (json.dumps({"primary_publication": {"id": 1}}), batch[3]["job_id"]),
            )
            c.execute("UPDATE jobs SET issue=123 WHERE id=?", (batch[4]["job_id"],))
        row = self.store.get(self.key)
        result = self.api.cancel_batch(
            {
                "items": [
                    *batch,
                    {"job_id": self.key, "expected_updated": row["updated"]},
                    {"job_id": "f" * 64, "expected_updated": 1},
                ]
            }
        )
        assert cast("list[object]", result["cancelled"]) == [batch[5]["job_id"]]
        skipped = cast("list[dict[str, object]]", result["skipped"])
        assert len(skipped) == BULK_SKIPPED_ROWS
        assert "QUEUE_ITEM_CHANGED" in [r["code"] for r in skipped]
        assert "JOB_NOT_FOUND" in [r["code"] for r in skipped]
        assert self.store.get(self.key)["state"] == "processing"

    def test_bulk_audit_error_rolls_back_entire_batch(self) -> None:
        """An audit error mid-batch rolls back the entire bulk operation."""
        batch = self.seed_batch(BULK_SKIPPED_ROWS + 3)
        trigger_key = cast("str", batch[5]["job_id"])
        postgres_url = cast("str | None", getattr(self.store, "pg_url", None))
        with self.store.db() as c:
            if postgres_url:
                c.execute(
                    "CREATE FUNCTION refuse() RETURNS trigger LANGUAGE plpgsql "
                    "AS $$ BEGIN RAISE EXCEPTION 'fixture'; END $$"
                )
                c.execute(
                    "CREATE TRIGGER block_batch_audit BEFORE INSERT ON queue_operator_actions "
                    "FOR EACH ROW WHEN (NEW.job_id='" + trigger_key + "') EXECUTE FUNCTION refuse()"
                )
            else:
                c.execute(
                    "CREATE TRIGGER block_batch_audit BEFORE INSERT ON queue_operator_actions "
                    "WHEN NEW.job_id='" + trigger_key + "' BEGIN SELECT RAISE(ABORT,'fixture'); END"
                )
        # A mid-batch audit abort surfaces as a database error mentioning the fixture.
        with pytest.raises(Exception, match=r"blocked|fixture"):
            self.api.cancel_batch({"items": batch})
        with self.store.db() as c:
            gone = c.execute("SELECT count(*) FROM jobs WHERE state='cancelled'").fetchone()
            assert gone is not None
            assert gone[0] == 0
            receipts = c.execute("SELECT count(*) FROM queue_operator_actions").fetchone()
            assert receipts is not None
            assert receipts[0] == 0

    def test_bulk_rejects_invalid_or_duplicate_input_without_partial_writes(self) -> None:
        """Invalid or duplicate bulk input is rejected with no partial writes."""
        batch = self.seed_batch(1)
        bad: object
        for bad in (
            {},
            {"items": []},
            {"items": batch * 4001},
            {"items": batch * 2},
            {"items": [*batch, {"job_id": "bad", "expected_updated": 1}]},
            {"items": [{"job_id": self.key, "expected_updated": True}]},
            {"items": [{"job_id": self.key, "expected_updated": float("nan")}]},
            {"items": [{"job_id": self.key, "expected_updated": 2**13000}]},
            {"items": batch, "state": "pending"},
        ):
            with pytest.raises(Failure, match="INVALID_QUEUE_CANCEL_BATCH"):
                self.api.cancel_batch(bad)
        assert self.store.get(cast("str", batch[0]["job_id"]))["state"] == "queued"

    def test_bulk_maximum_stays_inside_fixed_http_body_and_response_bounds(self) -> None:
        """The bulk maximum keeps request body and response within fixed bounds."""
        batch = self.seed_batch(MAX_CANCEL_BATCH)
        assert len(json.dumps({"items": batch}).encode()) < HTTP_BODY_CAP
        with self.store.db() as c:
            c.execute("UPDATE jobs SET state='processing'")
        result = self.api.cancel_batch({"items": batch})
        assert len(cast("list[object]", result["skipped"])) == MAX_CANCEL_BATCH
        assert len(json.dumps(result).encode()) < HTTP_BODY_CAP

    def test_query_and_cancel_validation(self) -> None:
        """Query and cancel endpoints validate their inputs and reject bad requests."""
        invalid_queries = cast(
            "tuple[dict[str, object], ...]",
            (
                {"state": "all;DROP TABLE jobs"},
                {"limit": True},
                {"limit": 101},
                {"offset": -1},
            ),
        )
        for bad in invalid_queries:
            with pytest.raises(Failure, match="INVALID_QUEUE_QUERY"):
                self.api.list(bad)
        invalid_cancels = cast(
            "tuple[dict[str, object], ...]",
            (
                {},
                {"job_id": self.key, "expected_updated": float("nan")},
                {"job_id": self.key, "expected_updated": True},
                {"job_id": "../", "expected_updated": 1},
            ),
        )
        for bad in invalid_cancels:
            with pytest.raises(Failure, match="INVALID_QUEUE_CANCEL"):
                self.api.cancel(bad)


if __name__ == "__main__":
    unittest.main()
