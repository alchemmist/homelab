# Type stub for the watchdog runtime writer_retirement sibling.
#
# The watchdog runtime scripts import each other as flat top-level modules
# (Python puts the script directory on sys.path); the mypy pass resolves the
# same names from this stub directory. Signatures mirror the implementation.

from collections.abc import Callable

def verify_window(
    uid: str,
    sample: Callable[[], tuple[dict[str, object], dict[str, object]]],
    require_stale_denied: Callable[[], object],
    require_idle: Callable[[], object],
    require_same_lock: Callable[[], object],
) -> None: ...
def local_inventory(
    kubeconfig: str, cri_config: str
) -> tuple[dict[str, object], dict[str, object]]: ...
