# Type stub for the watchdog runtime writer_permit sibling.
#
# The watchdog runtime scripts import each other as flat top-level modules
# (Python puts the script directory on sys.path); the mypy pass resolves the
# same names from this stub directory. Signatures mirror the implementation.
import subprocess
from collections.abc import Callable
from pathlib import Path

HELD: str
OWNER: Path

def withdraw(
    session: subprocess.Popen[bytes],
    expected: tuple[int, int],
    verify_cluster_owner: Callable[[], object],
) -> None: ...
def readmit(
    session: subprocess.Popen[bytes],
    expected: tuple[int, int],
    verify_native_retired: Callable[[], object],
) -> None: ...
def require_closed() -> None: ...
