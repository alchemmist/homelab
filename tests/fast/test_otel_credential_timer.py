"""No systemd calls or credential material required for status classification."""

import runpy
from pathlib import Path

import pytest

assess = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "scripts/check-otel-credential-timer.py")
)["assess"]


@pytest.mark.parametrize(
    ("substate", "service_state", "result", "end", "rc"),
    [
        ("waiting", "inactive", "success", "1000000", 0),
        ("elapsed", "inactive", "success", "", 1),
        ("waiting", "inactive", "success", "", 1),
        ("waiting", "inactive", "success", "1", 1),
        ("waiting", "inactive", "success", "999999999", 2),
        ("running", "activating", "success", "", 2),
        ("waiting", "failed", "exit-code", "1000000", 1),
    ],
)
def test_timer_receipt(substate: str, service_state: str, result: str, end: str, rc: int) -> None:
    assert (
        assess(
            {"ActiveState": "active", "SubState": substate},
            {
                "ActiveState": service_state,
                "Result": result,
                "ExecMainStatus": "0",
                "ExecMainExitTimestampMonotonic": end,
            },
            301000000,
        )[0]
        == rc
    )
