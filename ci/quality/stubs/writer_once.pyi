# Type stub for the watchdog runtime writer_once sibling; the mypy pass
# resolves the flat script-directory import from this stub directory.
# The watchdog argument is the server.Watchdog instance executing once;
# the pins and journal are the first-writer transaction locations.

from pathlib import Path

JOURNAL: Path
LOCK_PIN: tuple[int, int]
PERMIT_PIN: tuple[int, int]

def execute(watchdog: object) -> dict[str, object]: ...
