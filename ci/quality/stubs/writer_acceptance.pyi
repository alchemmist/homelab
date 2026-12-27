# Type stub for the watchdog runtime writer_acceptance sibling; the mypy pass
# resolves the flat script-directory import from this stub directory.
# Signatures mirror the implementation; the lock device/inode arrive from
# object-typed config reads, the shared DB/LOCK/EXE paths are the claimed
# writer's on-host locations.

from pathlib import Path

DB: Path
LOCK: Path
EXE: Path

def native_identity(device: int, inode: int) -> tuple[object, ...]: ...

def confirm(
    lock: object,
    device: object,
    inode: object,
    expected: tuple[object, ...] | None = None,
    deadline: float | None = None,
) -> None: ...
