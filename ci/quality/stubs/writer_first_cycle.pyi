# Type stub for the watchdog runtime writer_first_cycle sibling.
#
# The watchdog runtime scripts import each other as flat top-level modules
# (Python puts the script directory on sys.path); the mypy pass resolves the
# same names from this stub directory. Signatures mirror the implementation.

import subprocess
from collections.abc import Callable
from pathlib import Path

def first_cycle(
    session: subprocess.Popen[bytes],
    k: list[str],
    old: dict[str, object],
    lock_pin: tuple[int, int],
    permit_pin: tuple[int, int],
    journal: Path,
    check_source: Callable[[dict[str, object]], object],
    check_recovery: Callable[[], object],
) -> dict[str, object]: ...

def commissioned_source(old: dict[str, object]) -> None: ...
