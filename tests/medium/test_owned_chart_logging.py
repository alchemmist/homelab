"""Tests for logging in the owned Helm charts."""

import contextlib
import importlib.util
import io
import json
import logging
import subprocess
import sys
import unittest
from datetime import datetime
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "charts/spi-triage/files"))


class OwnedLoggingTests(unittest.TestCase):
    """Enforce the owned-chart logging contract per service."""

    def contract(self, row: dict[str, str], service: str) -> None:
        """Assert a row conforms to the owned logging contract."""
        assert row["service"] == service
        assert row["level"] in ["info", "warn", "error", "debug"]
        assert row["ts"].endswith("Z")
        datetime.fromisoformat(row["ts"])
        assert "\n" not in row["msg"]

    def test_worker_allowlist(self) -> None:
        """Worker allowlist."""
        from service import log_event

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            log_event(
                "stage_failed",
                "error",
                stage="secret\nbody",
                code="SECRET\nTOKEN",
                body="private",
                issue_number=123,
            )
        assert len(output.getvalue().splitlines()) == 1
        row = json.loads(output.getvalue())
        self.contract(cast("dict[str, str]", row), "spi-triage")
        assert "private" not in output.getvalue()
        assert "issue_number" not in row
        assert row["stage"] == "REDACTED"
        assert row["code"] == "REDACTED"

    def test_js_allowlist(self) -> None:
        """Js allowlist."""
        script = (
            "const {logEvent}=require('./charts/n8n/extensions/event-log'); "
            "logEvent('yandex-calendar','announcement_failed',"
            "{code:'HTTP_500',body:'private',id:'private'});"
        )
        output = subprocess.run(
            ["node", "-e", script], cwd=ROOT, capture_output=True, text=True, check=True
        )
        row = json.loads(output.stderr)
        self.contract(cast("dict[str, str]", row), "n8n-extensions")
        assert row["level"] == "error"
        assert "private" not in output.stderr

    def test_watchdog_exception_is_safe(self) -> None:
        """Watchdog exception is safe."""
        spec = importlib.util.spec_from_file_location(
            "watchdog_logging", ROOT / "charts/open-terminal/files/browser_watchdog.py"
        )
        assert spec is not None
        assert spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)

        def raise_private_payload() -> None:
            payload = "private\ncredential"
            raise ValueError(payload)

        record: logging.LogRecord
        try:
            raise_private_payload()
        except ValueError:
            record = logging.LogRecord("test", logging.ERROR, "", 0, "private", (), sys.exc_info())

        raw = module.JsonFormatter().format(record)
        self.contract(json.loads(raw), "open-terminal-browser-watchdog")
        assert "private" not in raw
        assert len(raw.splitlines()) == 1
