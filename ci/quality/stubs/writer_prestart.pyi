# Type stub for the watchdog runtime writer_prestart sibling.
#
# The watchdog runtime scripts import each other as flat top-level modules
# (Python puts the script directory on sys.path); the mypy pass resolves the
# same names from this stub directory. Signatures mirror the implementation.
from pathlib import Path

KUBECONFIG: str
CRI: str
LOCK: Path
IMAGE: str

def require_denial() -> None: ...
def verify(uid: str, device: int, inode: int) -> None: ...
