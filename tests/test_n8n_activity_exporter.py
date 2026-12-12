"""Offline checks for the read-only n8n activity exporter."""

import importlib.util
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

PATH = Path(__file__).resolve().parents[1] / "charts/monitoring-k3s/files/n8n-activity-exporter.py"
spec = importlib.util.spec_from_file_location("observer", PATH)
assert spec is not None
assert spec.loader is not None
observer: types.ModuleType = importlib.util.module_from_spec(spec)
spec.loader.exec_module(observer)


class ActivityTest(unittest.TestCase):
    """Check start-time counting, separate running fetches, and read-only source."""

    def test_count_by_start_not_completion_and_no_duplicates(self) -> None:
        """Count distinct starts in each window and ignore a late completion."""
        now = observer.timestamp("2026-11-07T10:00:00Z")
        rows = [
            {"id": "1", "startedAt": "2026-11-07T09:58:00Z", "status": "success"},
            {"id": "1", "startedAt": "2026-11-07T09:58:00Z", "status": "success"},
            {"id": "2", "startedAt": "2026-11-07T09:30:00Z", "status": "error"},
            {
                "id": "3",
                "startedAt": "2026-11-07T08:00:00Z",
                "stoppedAt": "2026-11-07T09:59:00Z",
                "status": "success",
            },
            {"id": "4", "startedAt": "2026-11-07T09:59:00Z", "status": "waiting"},
        ]
        counts = observer.summarize(rows, now)
        assert counts["success", 300] == 1
        assert counts["success", 3600] == 1
        assert counts["error", 300] == 0
        assert counts["error", 3600] == 1
        assert counts["running", 300] == 0
        assert counts["waiting", 300] == 1

    def test_running_is_fetched_separately_and_old_runs_still_count(self) -> None:
        """Count an old running row fetched by the explicit running query."""
        with patch.object(
            observer,
            "get_page",
            lambda _cursor=None, status=None: {
                "data": [{"id": "old", "startedAt": "2020-01-01T00:00:00Z", "status": "running"}]
                if status
                else [],
                "nextCursor": None,
            },
        ):
            assert observer.collect()["running", 0] == 1

    def test_scan_budget_does_not_publish_partial_counts(self) -> None:
        """Refuse a history scan that never reaches the end of the window."""
        with (
            patch.object(
                observer,
                "get_page",
                lambda *_a, **_k: {"data": [], "nextCursor": "more"},
            ),
            pytest.raises(RuntimeError, match="scan exceeds"),
        ):
            observer.collect()

    def test_read_only_and_no_execution_payloads(self) -> None:
        """Require the exporter source to stay read-only and free of payload prints."""
        source = PATH.read_text()
        assert '"includeData": "false"' in source
        assert "method=" not in source
        assert "print(" not in source
