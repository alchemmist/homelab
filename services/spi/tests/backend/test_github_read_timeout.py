"""Semantic read patience; no network, credentials or inference.

READ_TIMEOUT_SECONDS/RESET_DELAY_LOWER_BOUND/RESET_DELAY_UPPER_BOUND/
WRITE_FAILURE_BUDGET/ANALYSIS_COMPLETE_STAGE pin the read-patience and
restart windows asserted by these regressions; PRESERVED_TABLE_QUERIES
are the allowlisted audit tables whose full contents must survive
restarts.
"""

import copy
import tempfile
import time
import unittest
from pathlib import Path
from typing import Final, cast, override
from unittest.mock import Mock

import pytest
import test_triage as f
from core import PATIENT_TRANSIENT, Failure, Store
from integrations import REQUEST_DEADLINE, GitHub
from service import Engine, GitHubApi

READ_TIMEOUT_SECONDS: Final[int] = 60
RESET_DELAY_LOWER_BOUND: Final[int] = 61
RESET_DELAY_UPPER_BOUND: Final[int] = 63
WRITE_FAILURE_BUDGET: Final[int] = 8
ANALYSIS_COMPLETE_STAGE: Final[int] = 3
PRESERVED_TABLE_QUERIES: Final[dict[str, str]] = {
    "snapshot_budget": "SELECT * FROM snapshot_budget",
    "match_review_v3": "SELECT * FROM match_review_v3",
    "job_failure_budget": "SELECT * FROM job_failure_budget",
    "llm_admission": "SELECT * FROM llm_admission",
}


class GitHubReadTimeoutTests(unittest.TestCase):
    """Semantic GET-timeout patience across every method and failure code."""

    def test_only_known_semantic_get_timeout(self) -> None:
        """Only typed GET read failures defer; everything else stays finite.

        Unrelated transport timeouts are not reinterpreted either.
        """
        with tempfile.TemporaryDirectory() as tmp:
            token = Path(tmp) / "token"
            token.write_text("test-only")
            for method in ("GET", "POST", "PATCH", "PUT", "DELETE"):
                for code in (
                    "UPSTREAM_TIMEOUT",
                    "HTTP_401",
                    "HTTP_403",
                    "HTTP_429",
                    "HTTP_500",
                    "INVALID_UPSTREAM_JSON",
                    "UPSTREAM_NETWORK_ERROR",
                    "REQUEST_BUDGET_EXCEEDED",
                    "INVALID_GITHUB_PAGE",
                    "INVALID_PRIMARY_REFERENCE",
                ):
                    with self.subTest(method=method, code=code):
                        original = Failure(code)
                        http = Mock()
                        http.request.side_effect = original
                        github = GitHub(http, str(token))
                        with pytest.raises(Failure) as caught:
                            github.request(method, "/issues")
                        if method == "GET" and code in (
                            "UPSTREAM_TIMEOUT",
                            "UPSTREAM_NETWORK_ERROR",
                        ):
                            assert caught.value.code == (
                                "GITHUB_READ_TIMEOUT"
                                if code == "UPSTREAM_TIMEOUT"
                                else "GITHUB_READ_NETWORK_ERROR"
                            )
                            assert caught.value.retry_after == READ_TIMEOUT_SECONDS
                        else:
                            assert caught.value is original
            http = Mock()
            github = GitHub(http, str(token))
            http.request.side_effect = TimeoutError("not a typed Failure")
            with pytest.raises(TimeoutError):
                github.request("GET", "/issues")

    def test_durable_patient_restart_and_later_snapshot(self) -> None:
        """Read-deferred jobs keep all prior stage results across restarts."""
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "jobs.sqlite")
            key = cast("str", store.enqueue(f.event())["job_id"])
            store.claim()
            result: dict[str, object] = {
                "match_progress_v3": {"proof": "retained"},
                "report": f.report(),
            }
            store.save(key, 2, result)
            with store.db() as c:
                c.execute("INSERT INTO snapshot_budget VALUES(?,?,?)", (key, 2, "{}"))
                c.execute("INSERT INTO match_review_v3 VALUES(?,?)", (key, "{}"))
                c.execute("INSERT INTO job_failure_budget VALUES(?,?)", (key, 3))
                c.execute(
                    "INSERT INTO llm_admission(tokens,expires,active) VALUES(?,?,?)",
                    (123, 9999999999, 0),
                )
                c.execute("UPDATE jobs SET attempts=100 WHERE id=?", (key,))

            def preserved() -> dict[str, list[tuple[object, ...]]]:
                """Snapshot the audited tables' full rows for a comparison."""
                with store.db() as c:
                    return {
                        name: [tuple(r) for r in c.execute(query)]
                        for name, query in PRESERVED_TABLE_QUERIES.items()
                    }

            before = preserved()
            token = Path(tmp) / "token"
            token.write_text("test-only")
            http = Mock()
            http.request.side_effect = Failure("UPSTREAM_TIMEOUT")
            github = GitHub(http, str(token))
            for _ in range(3):
                old = copy.deepcopy(store.get(key))
                with pytest.raises(Failure) as caught:
                    github.open_signature()
                error = caught.value
                store.fail(key, error.code, error.retry_after, error.rate_metadata)
                store = Store(store.path)
                row = store.get(key)
                assert row["result"] == old["result"]
                assert row["attempts"] == old["attempts"]
                assert row["error"] == "GITHUB_READ_TIMEOUT"
                assert row["state"] == "retry"
                assert (
                    RESET_DELAY_LOWER_BOUND
                    <= (cast("int", row["available"]) - cast("int", row["updated"]))
                    <= RESET_DELAY_UPPER_BOUND
                )
                assert preserved() == before
                assert not store.claim().get("job_id")
                with store.db() as c:
                    c.execute("UPDATE jobs SET available=0 WHERE id=?", (key,))
                assert store.claim()["job_id"] == key
            http.request.side_effect = None
            http.request.return_value = []
            assert github.snapshot() == []
            model = Mock()
            model.analyze.return_value = f.report()
            model.analyze(f.event(), store.get(key)["result"])
            model.analyze.assert_called_once()
            assert preserved() == before

    def test_write_timeout_is_finite_and_intent_preserved(self) -> None:
        """Write timeouts stay finite and never erase the durable intent."""
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "jobs.sqlite")
            key = cast("str", store.enqueue(f.event())["job_id"])
            store.claim()
            with store.db() as c:
                c.execute("UPDATE jobs SET intent=? WHERE id=?", ("durable-intent", key))
            for _ in range(WRITE_FAILURE_BUDGET):
                store.fail(key, "UPSTREAM_TIMEOUT")
            assert "UPSTREAM_TIMEOUT" not in PATIENT_TRANSIENT
            assert store.get(key)["state"] == "dead"
            assert store.get(key)["intent"] == "durable-intent"

    def test_write_network_error_remains_finite(self) -> None:
        """Write network errors stay finite and preserve the durable intent."""
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "jobs.sqlite")
            key = cast("str", store.enqueue(f.event())["job_id"])
            store.claim()
            with store.db() as c:
                c.execute("UPDATE jobs SET intent=? WHERE id=?", ("durable-intent", key))
            for _ in range(WRITE_FAILURE_BUDGET):
                store.fail(key, "UPSTREAM_NETWORK_ERROR")
            assert "UPSTREAM_NETWORK_ERROR" not in PATIENT_TRANSIENT
            assert store.get(key)["state"] == "dead"
            assert store.get(key)["intent"] == "durable-intent"


class EngineReadRecoveryTests(unittest.TestCase):
    """Analyze-stage read recovery against the shared engine fixture.

    The attributes below are provided by the fixture.EngineTests.setUp
    delegation.
    """

    tmp: tempfile.TemporaryDirectory[str]
    store: Store
    github: Mock
    model: Mock
    engine: Engine

    @override
    def setUp(self) -> None:
        """Create the shared engine fixture for the read-recovery flow."""
        f.EngineTests.setUp(cast("f.EngineTests", self))

    @override
    def tearDown(self) -> None:
        """Remove the shared engine fixture."""
        f.EngineTests.tearDown(cast("f.EngineTests", self))

    def test_actual_analyze_resumes_after_read_deadline(self) -> None:
        """Analyze defers on read timeouts and resumes without a paid replay.

        Another job can acquire while the read patiently waits.
        """
        key = cast("str", self.store.enqueue(f.event())["job_id"])
        self.store.claim()
        self.engine.run("match", key)
        self.engine.run("collect", key)
        old = copy.deepcopy(self.store.get(key)["result"])
        token = Path(self.tmp.name) / "token"
        token.write_text("test-only")
        http = Mock()
        http.request.side_effect = Failure("UPSTREAM_TIMEOUT")
        self.engine.github = cast("GitHubApi", GitHub(http, str(token)))
        REQUEST_DEADLINE.at = time.monotonic() + 1
        try:
            with pytest.raises(Failure) as caught:
                self.engine.run("analyze", key)
            assert caught.value.code == "GITHUB_READ_TIMEOUT"
            self.store.fail(key, caught.value.code, caught.value.retry_after)
        finally:
            if hasattr(REQUEST_DEADLINE, "at"):
                del REQUEST_DEADLINE.at
        assert self.store.get(key)["result"] == old
        self.model.analyze.assert_not_called()
        other = self.store.enqueue(f.event(start="2026-11-03T15:00:00Z"))["job_id"]
        assert self.store.claim()["job_id"] == other
        self.store.fail(cast("str", other), "HTTP_403")
        with self.store.db() as c:
            c.execute("UPDATE jobs SET available=0 WHERE id=?", (key,))
        assert self.store.claim()["job_id"] == key
        http.request.side_effect = None
        http.request.return_value = []
        self.engine.run("analyze", key)
        self.model.analyze.assert_called_once()
        assert self.store.get(key)["stage"] == ANALYSIS_COMPLETE_STAGE
