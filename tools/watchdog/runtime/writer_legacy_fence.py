"""Exchange the inactive legacy fragment with a mask without losing its inode."""

import ctypes
import hashlib
import os
import stat
import subprocess
from pathlib import Path


UNIT = "homelab-vpn-primary.service"
BASE = Path("/etc/systemd/system")
SAVED = ".homelab-vpn-primary.first-migration"


def swap(base, source_stat, fragment_hash, *, restore=False):
    """Caller holds the watchdog transaction lock and has inhibited its timer."""
    fd = os.open(base, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        parent = os.fstat(fd)
        if parent.st_uid != 0 or parent.st_mode & 0o022:
            raise RuntimeError("Unsafe unit directory")
        fragment = base / (SAVED if restore else UNIT)
        mask = base / (UNIT if restore else SAVED)
        info = fragment.lstat()
        if not (
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 0
            and info.st_nlink == 1
            and not info.st_mode & 0o022
            and (info.st_dev, info.st_ino) == source_stat
            and hashlib.sha256(fragment.read_bytes()).hexdigest() == fragment_hash
        ):
            raise RuntimeError("Legacy unit changed")
        if not restore:
            os.symlink("/dev/null", mask.name, dir_fd=fd)
        ms = mask.lstat()
        if not (
            stat.S_ISLNK(ms.st_mode)
            and ms.st_uid == 0
            and os.readlink(mask) == "/dev/null"
        ):
            raise RuntimeError("Invalid legacy mask")
        exchange = ctypes.CDLL(None, use_errno=True).renameat2
        if exchange(fd, UNIT.encode(), fd, SAVED.encode(), 2) != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
        os.fsync(fd)
        if not os.path.samestat(info, mask.lstat()) or not os.path.samestat(
            ms, fragment.lstat()
        ):
            raise RuntimeError("Unexpected exchange result; inspect")
        if restore:
            os.unlink(SAVED, dir_fd=fd)
            os.fsync(fd)
    finally:
        os.close(fd)
    subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=10)
