"""WireGuard TCP transport health probe with restart bookkeeping."""

import json
import subprocess
import time
from pathlib import Path

STATE = Path("/run/wireguard-tcp-transport-health/state.json")
RESTART_FAILURES = 3
RESTART_COOLDOWN_SECONDS = 60
BOOT_GRACE_SECONDS = 60
BOOTTIME_CLOCK_ATTR = "CLOCK_BOOTTIME"


def next_state(
    state: dict[str, float], now: float, *, healthy: bool
) -> tuple[dict[str, float], bool]:
    """Fold one probe result into the restart bookkeeping state."""
    if healthy:
        return {"failures": 0, "restarted": state.get("restarted", 0)}, False
    failures = state.get("failures", 0) + 1
    restarted = state.get("restarted", 0)
    restart = (
        failures >= RESTART_FAILURES
        and now - restarted >= RESTART_COOLDOWN_SECONDS
        and now >= BOOT_GRACE_SECONDS
    )
    return {
        "failures": 0 if restart else failures,
        "restarted": now if restart else restarted,
    }, restart


def main() -> None:
    """Probe the transport peer once and restart the service when told to."""
    boottime = getattr(time, BOOTTIME_CLOCK_ATTR)
    now = time.clock_gettime(boottime)
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    try:
        result = subprocess.run(
            ["ping", "-n", "-c", "1", "-W", "2", "10.250.0.2"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
        healthy = result.returncode == 0
    except subprocess.TimeoutExpired:
        healthy = False
    state, restart = next_state(state, now, healthy=healthy)
    STATE.write_text(json.dumps(state))
    if restart:
        subprocess.run(
            ["systemctl", "restart", "wireguard-tcp-transport.service"], check=True, timeout=20
        )


if __name__ == "__main__":
    main()
