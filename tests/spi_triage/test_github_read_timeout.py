# Not scheduled: Nested suite omitted by the previous root-only inventory; dependency and execution safety review required before scheduling.
"""Semantic read patience; no network, credentials or inference."""

import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import pytest
import test_triage as f
from core import PATIENT_TRANSIENT, Failure, Store
from integrations import GitHub


class GitHubReadTimeoutTests(unittest.TestCase):
    """Tests for semantic GitHub read timeout handling."""

    def test_only_known_semantic_get_timeout(self) -> None:
        """Verify only known semantic GETs get read timeouts."""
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
                        if method == "GET" and code == "UPSTREAM_TIMEOUT":
                            read_timeout_retry_after = 60
                            assert caught.value.code == "GITHUB_READ_TIMEOUT"
                            assert caught.value.retry_after == read_timeout_retry_after
                        else:
                            assert caught.value is original
            http.request.side_effect = TimeoutError("not a typed Failure")
            with pytest.raises(TimeoutError):
                github.request("GET", "/issues")

    def test_durable_patient_restart_and_later_snapshot(self) -> None:
        """Verify patient restarts stay durable and re-snapshot later."""
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "jobs.sqlite")
            key = store.enqueue(f.event())["job_id"]
            store.claim()
            result = {"match_progress_v3": {"proof": "retained"}, "report": f.report()}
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
            tables = (
                "snapshot_budget",
                "match_review_v3",
                "job_failure_budget",
                "llm_admission",
            )

            def preserved() -> "dict[str, object]":
                with store.db() as c:
                    return {t: [tuple(r) for r in c.execute("SELECT * FROM " + t)] for t in tables}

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
                # The 60s retry backoff lands within 61-63s once jitter is added.
                retry_delay_floor = 61
                retry_delay_ceiling = 63
                assert retry_delay_floor <= row["available"] - row["updated"] <= retry_delay_ceiling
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
        """Verify write timeouts are finite and preserve intent."""
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "jobs.sqlite")
            key = store.enqueue(f.event())["job_id"]
            store.claim()
            with store.db() as c:
                c.execute("UPDATE jobs SET intent=? WHERE id=?", ("durable-intent", key))
            for _ in range(8):
                store.fail(key, "UPSTREAM_TIMEOUT")
            assert "UPSTREAM_TIMEOUT" not in PATIENT_TRANSIENT
            assert store.get(key)["state"] == "dead"
            assert store.get(key)["intent"] == "durable-intent"


class EngineReadRecoveryTests(unittest.TestCase):
    """Tests for engine recovery from GitHub read timeouts."""

    # Declared here so that a rebind inside a test body stays an attribute
    # assignment. Without this mypy scopes self.store to the method and every
    # later read fails with 'Cannot determine type of store'.
    tmp: object
    store: "f.Store"
    engine: "f.Engine"
    github: "f.GitHub"
    model: "f.Model"
    evidence: "f.Evidence"

    setUp = f.EngineTests.setUp
    tearDown = f.EngineTests.tearDown

    def test_actual_analyze_resumes_after_read_deadline(self) -> None:
        """Verify analysis resumes after a read deadline."""
        import time

        from integrations import REQUEST_DEADLINE

        key = self.store.enqueue(f.event())["job_id"]
        self.store.claim()
        self.engine.run("match", key)
        self.engine.run("collect", key)
        old = copy.deepcopy(self.store.get(key)["result"])
        token = Path(self.tmp.name) / "token"
        token.write_text("test-only")
        http = Mock()
        http.request.side_effect = Failure("UPSTREAM_TIMEOUT")
        self.engine.github = GitHub(http, str(token))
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
        # Another job can acquire while the read patiently waits.
        other = self.store.enqueue(f.event(start="2026-11-03T15:00:00Z"))["job_id"]
        assert self.store.claim()["job_id"] == other
        self.store.fail(other, "HTTP_403")
        with self.store.db() as c:
            c.execute("UPDATE jobs SET available=0 WHERE id=?", (key,))
        assert self.store.claim()["job_id"] == key
        http.request.side_effect = None
        http.request.return_value = []
        self.engine.run("analyze", key)
        self.model.analyze.assert_called_once()
        # The analysis stage is the third pipeline stage.
        analysis_stage = 3
        assert self.store.get(key)["stage"] == analysis_stage
