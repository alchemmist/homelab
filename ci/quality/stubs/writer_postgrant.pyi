# Type stub for the watchdog runtime writer_postgrant sibling.
#
# The watchdog runtime scripts import each other as flat top-level modules
# (Python puts the script directory on sys.path); the mypy pass resolves the
# same names from this stub directory. Signatures mirror the implementation.
import subprocess
from collections.abc import Callable

def require_absent_udp() -> None: ...
def recover(
    session: subprocess.Popen[bytes],
    k: list[str],
    name: str,
    pinned: tuple[str, str, int, str],
    lock_pin: tuple[int, int],
    permit_pin: tuple[int, int],
    log: Callable[[str], object],
    deadline: float,
    accepted_owner: Callable[[tuple[object, ...]], object] | None = None,
) -> dict[str, object]: ...
