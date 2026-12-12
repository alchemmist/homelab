# Type stub for the watchdog runtime writer_native_admission sibling.
#
# The watchdog runtime scripts import each other as flat top-level modules
# (Python puts the script directory on sys.path); the mypy pass resolves the
# same names from this stub directory. Signatures mirror the implementation.

import subprocess
from collections.abc import Callable

def start_retired(
    coordinator: subprocess.Popen[bytes],
    old: dict[str, object],
    lock_pin: tuple[int, int],
    deadline: float,
) -> tuple[object, ...]: ...
def commissioned(remaining: Callable[[], float]) -> None: ...
