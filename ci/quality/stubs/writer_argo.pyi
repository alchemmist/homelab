# Type stub for the watchdog runtime writer_argo sibling.
#
# The watchdog runtime scripts import each other as flat top-level modules
# (Python puts the script directory on sys.path); the mypy pass resolves the
# same names from this stub directory. Signatures mirror the implementation.
import subprocess
from collections.abc import Callable

REVISION: str
POLICY: list[tuple[str, str, str]]

def patch(app: dict[str, object], phase: str) -> list[dict[str, object]]: ...
def submit(
    k: list[str],
    phase: str,
    session: subprocess.Popen[bytes],
    authorize: Callable[[], object],
    preview: bool = False,
) -> None: ...
