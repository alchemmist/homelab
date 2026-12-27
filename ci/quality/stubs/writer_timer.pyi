# Type stub for the watchdog runtime writer_timer sibling; the mypy pass
# resolves the flat script-directory import from this stub directory.
# The watchdog argument is the server.Watchdog instance driving the cycle;
# receipt/sync are the durable journal helpers the timer shares.

from pathlib import Path

def tick(watchdog: object) -> dict[str, object]: ...
def receipt(directory: Path, name: str, data: dict[str, object]) -> None: ...
def sync(directory: Path) -> None: ...
