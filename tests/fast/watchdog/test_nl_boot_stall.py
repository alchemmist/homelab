"""Exercise the NL boot exception without touching services or VPN state."""

import runpy
from pathlib import Path
from unittest.mock import Mock

import pytest

SERVER = Path(__file__).resolve().parents[3] / "tools/watchdog/runtime/server.py"
REPORT = (
    "ActiveState=activating\nSubState=start\n"
    "ActiveEnterTimestampMonotonic=0\nInactiveExitTimestampMonotonic=1000000"
)
ERRORS = ["TCP listener unavailable: 32087", "Public VPN TLS/WebSocket handshake failed"]


@pytest.mark.parametrize(
    "case",
    [
        "eligible",
        "early",
        "disabled",
        "wrong-host",
        "running",
        "restarting",
        "previously-ready",
        "bad-clock",
        "duplicate",
        "occupied",
        "only-tls",
        "interlock",
        "warm-disabled",
        "recovered",
    ],
)
def test_first_start_only(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    module = runpy.run_path(str(SERVER))
    monkeypatch.setenv("HOMELAB_NL_BOOT_RECOVERY", "" if case == "disabled" else "socrat-2")
    monkeypatch.setattr(
        module["socket"], "gethostname", lambda: "socrat-4" if case == "wrong-host" else "socrat-2"
    )
    monkeypatch.setattr(
        module["time"], "monotonic_ns", lambda: (300 if case == "early" else 301) * 10**9
    )
    w = module["Watchdog"](
        {
            "coordinated_return": True,
            "warm_return_enabled": case != "warm-disabled",
            "writer_interlock": case == "interlock",
        }
    )
    w.service_active = Mock(return_value=True)
    w.occupied = Mock(return_value=[("tcp", 32087)] if case == "occupied" else [])
    w.processes = Mock(return_value=[])
    reports = {
        "running": REPORT.replace("activating", "active"),
        "restarting": REPORT.replace("=start", "=auto-restart"),
        "previously-ready": REPORT.replace("=0", "=1"),
        "bad-clock": REPORT.replace("1000000", "0"),
        "duplicate": REPORT + "\nSubState=start",
    }
    w.command = Mock(return_value=reports.get(case, REPORT))
    health = {
        "healthy": case == "recovered",
        "errors": ERRORS[1:] if case == "only-tls" else ERRORS,
    }
    assert w.fencing_evidence(health) is (case == "eligible")
