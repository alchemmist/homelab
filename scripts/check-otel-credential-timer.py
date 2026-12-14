"""Read-only host-local OTel timer check. No credential files or service starts."""

import json
import subprocess
import sys
import time

UNIT = "homelab-otel-credentials"
RECENT_COMPLETION_US = 300_000_000


def show(suffix: str, keys: list[str]) -> dict[str, str]:
    """Read one systemd unit's requested properties into a field map."""
    out = subprocess.check_output(
        ["systemctl", "show", UNIT + "." + suffix, "--property=" + ",".join(keys)],
        text=True,
        timeout=5,
    )
    fields = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    if not set(keys) <= fields.keys():
        msg = "incomplete systemd metadata"
        raise ValueError(msg)
    return fields


def assess(timer: dict[str, str], service: dict[str, str], now_us: int) -> tuple[int, str]:
    """Return the exit code and reason for the credential-timer headroom."""
    if timer["ActiveState"] != "active" or timer["SubState"] == "elapsed":
        return 1, "timer_not_scheduled"
    if service["ActiveState"] == "failed" or service["Result"] not in ("", "success"):
        return 1, "service_failed"
    if service["ActiveState"] in ("activating", "active") or timer["SubState"] == "running":
        return 2, "run_in_progress"
    if timer["SubState"] != "waiting":
        return 2, "unexpected_timer_state"
    end_us = int(service["ExecMainExitTimestampMonotonic"] or 0)
    if end_us == 0 or service["ExecMainStatus"] != "0":
        return 1, "no_successful_completion"
    age = now_us - end_us
    if age < 0:
        return 2, "inconsistent_clock"
    if age > RECENT_COMPLETION_US:
        return 1, "completion_older_than_5min"
    return 0, "waiting_recent_success"


def main() -> tuple[int, str]:
    """Report the credential-timer headroom verdict."""
    timer = show("timer", ["ActiveState", "SubState"])
    service = show(
        "service",
        ["ActiveState", "Result", "ExecMainStatus", "ExecMainExitTimestampMonotonic"],
    )
    return assess(timer, service, time.monotonic_ns() // 1000)


if __name__ == "__main__":
    try:
        rc, reason = main()
    except (OSError, ValueError, subprocess.SubprocessError):
        rc, reason = 2, "observation_unavailable"
    sys.stdout.write(json.dumps({"timer": UNIT, "status": reason}) + "\n")
    sys.exit(rc)
