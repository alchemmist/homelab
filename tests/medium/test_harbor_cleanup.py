"""Check Harbor deletion recovery without network access."""

import datetime as dt
import runpy
import unittest
from pathlib import Path
from typing import override
from unittest.mock import Mock, patch

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/harbor-cleanup.py"


class HarborCleanupTests(unittest.TestCase):
    """Exercise bounded retries and state checks."""

    @override
    def setUp(self) -> None:
        """Load a fresh script and isolate external calls."""
        self.remove = runpy.run_path(str(SCRIPT))["remove"]
        self.scope = self.remove.__globals__
        self.old = {
            "id": 1,
            "tags": [],
            "digest": "sha256:" + "1" * 64,
            "type": "IMAGE",
            "push_time": "2024-01-01T00:00:00Z",
        }
        self.api = Mock()
        self.pins = Mock(return_value=set())
        self.scope.update(api=self.api, protected=self.pins, time=Mock())
        self.error = self.scope["DeadlockError"]("test")

    def attempt(self) -> None:
        """Run one candidate through the real retention checks."""
        self.remove(
            "spi-triage", self.old, set(), dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
        )

    def test_retry(self) -> None:
        """Require read-back before a second DELETE."""
        self.api.side_effect = [self.old, self.error, self.old, None]
        self.attempt()
        assert [len(c.args) for c in self.api.call_args_list] == [1, 2, 1, 2]

    def test_absent_or_changed(self) -> None:
        """Never repeat a write when the artifact vanished or changed."""
        for item in (
            None,
            {**self.old, "id": 2},
            {**self.old, "tags": [{"name": "release"}]},
        ):
            self.api.reset_mock()
            self.api.side_effect = [self.old, self.error, item]
            self.attempt()
            assert self.api.call_count == 3

    def test_new_pin(self) -> None:
        """Protect a deployment added during backoff."""
        self.pins.return_value = {self.old["digest"]}
        self.api.side_effect = [self.old, self.error, self.old]
        self.attempt()
        assert self.api.call_count == 3

    def test_bounded(self) -> None:
        """Propagate persistent deadlocks after three attempts."""
        self.api.side_effect = [self.old, self.error] * 3
        with pytest.raises(self.scope["DeadlockError"]):
            self.attempt()
        assert self.api.call_count == 6

    def test_http_status(self) -> None:
        """Only a specific PostgreSQL failure permits replay."""
        api = runpy.run_path(str(SCRIPT))["api"]
        run = Mock(side_effect=["SQLSTATE 40P01\n500", "unknown\n500"])
        with patch.object(
            Path,
            "read_text",
            return_value='{"name":"robot$homelab+agent","secret":"fake"}',
        ):
            api.__globals__["run"] = run
            with pytest.raises(api.__globals__["DeadlockError"]):
                api("test", "DELETE")
            with pytest.raises(RuntimeError, match="HTTP 500"):
                api("test", "DELETE")

    def test_masked_deadlock(self) -> None:
        """Require matching request, artifact and SQLSTATE on a single log line."""
        api = runpy.run_path(str(SCRIPT))["api"]
        request = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        path = "spi-triage/artifacts/sha256:" + "1" * 64
        line = (
            f'middleware="quota" requestID="{request}" '
            f'url="/api/v2.0/projects/homelab/repositories/{path}" SQLSTATE 40P01'
        )
        response = f"unknown\n500:{request}"
        with patch.object(
            Path,
            "read_text",
            return_value='{"name":"robot$homelab+agent","secret":"fake"}',
        ):
            api.__globals__["run"] = Mock(side_effect=[response, line])
            with pytest.raises(api.__globals__["DeadlockError"]):
                api(path, "DELETE")
            for other in (
                line.replace(request, "other"),
                line.replace(path, "other"),
                line.replace("SQLSTATE", "\nSQLSTATE"),
            ):
                api.__globals__["run"] = Mock(side_effect=[response, other])
                with pytest.raises(RuntimeError, match="HTTP 500"):
                    api(path, "DELETE")
