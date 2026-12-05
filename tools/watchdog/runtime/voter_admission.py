"""Host half of Moscow's prospective voter-preserving socket admission barrier.

Only for a commissioned barrier-aware launcher; no automatic enablement. Call
under the transaction lock and retain the context through native startup.
"""

import contextlib
import fcntl
import os
import stat
from pathlib import Path


@contextlib.contextmanager
def exclusive(path: Path, expected: tuple[int, int]):
    """Never wait, create, unlink, or accept an inode other than the commissioned one."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:

        def identity():
            info = os.fstat(fd)
            if (
                (info.st_dev, info.st_ino) != expected
                or info.st_uid != 0
                or info.st_mode != stat.S_IFREG | 0o444
                or info.st_nlink != 1
                or not os.path.samestat(info, path.lstat())
            ):
                raise RuntimeError("Invalid direct admission barrier identity")

        identity()
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        identity()
        yield
        identity()
    finally:
        os.close(fd)
