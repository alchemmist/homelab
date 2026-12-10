"""One-use conntrack mark reservations for a separately owned trial namespace."""

import os
import stat
from pathlib import Path


def reserve_mark(directory: Path, epoch: int) -> int:
    """Burn the exact nonzero mark before preparing any selector transaction."""
    if type(epoch) is not int or not 1 <= epoch <= 0xFFFFFFFF:
        raise ValueError("INVALID_FLOW_EPOCH")
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("PRIVATE_MARK_DIRECTORY_REQUIRED")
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
