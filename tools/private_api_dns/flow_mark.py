"""One-use conntrack mark reservations for a separately owned trial namespace."""

import os
import stat
from pathlib import Path

MAX_MARK = 0xFFFFFFFF
MARK_DIRECTORY_MODE = 0o700


def reserve_mark(directory: Path, epoch: int) -> int:
    """Burn the exact nonzero mark before preparing any selector transaction."""
    if type(epoch) is not int or not 1 <= epoch <= MAX_MARK:
        msg = "INVALID_FLOW_EPOCH"
        raise ValueError(msg)
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != MARK_DIRECTORY_MODE:
            msg = "PRIVATE_MARK_DIRECTORY_REQUIRED"
            raise ValueError(msg)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        token = os.open(f"mark-{epoch:08x}", flags, 0o600, dir_fd=fd)
        try:
            os.fsync(token)
        finally:
            os.close(token)
        os.fsync(fd)
        return epoch
    finally:
        os.close(fd)
