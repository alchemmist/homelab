# Type stub for the watchdog runtime writer_timer_return sibling.
#
# The watchdog runtime scripts import each other as flat top-level modules
# (Python puts the script directory on sys.path); the mypy pass resolves the
# same names from this stub directory. Signatures mirror the implementation.
from pathlib import Path

from server import Watchdog

def resume(watchdog: Watchdog, journal: Path, boot: str) -> dict[str, object]: ...
