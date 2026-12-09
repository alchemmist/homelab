"""Typed surface of the watchdog runtime voter native preflight."""

from pathlib import Path

BASE: Path

def allowed() -> bool:
    """Report whether the queued voter systemd job may still fire."""
    ...

def secure_json(path: Path) -> dict[str, object]:
    """Read one root-owned, non-writable, unlinked transaction file."""
    ...
