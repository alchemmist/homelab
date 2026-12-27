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


def swap(
    base: Path, source_stat: tuple[int, int], fragment_hash: str, *, restore: bool = False
) -> None:
    """Caller holds the watchdog transaction lock and has inhibited its timer."""
    fd = os.open(base, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        parent = os.fstat(fd)
        if parent.st_uid != 0 or parent.st_mode & 0o022:
            refused = "Unsafe unit directory"
            raise RuntimeError(refused)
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
            refused = "Legacy unit changed"
            raise RuntimeError(refused)
        if not restore:
            os.symlink("/dev/null", mask.name, dir_fd=fd)
        ms = mask.lstat()
        if not (
            stat.S_ISLNK(ms.st_mode) and ms.st_uid == 0 and str(mask.readlink()) == "/dev/null"
        ):
            refused = "Invalid legacy mask"
            raise RuntimeError(refused)
        exchange = ctypes.CDLL(None, use_errno=True).renameat2
        if exchange(fd, UNIT.encode(), fd, SAVED.encode(), 2) != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
        os.fsync(fd)
        if not os.path.samestat(info, mask.lstat()) or not os.path.samestat(ms, fragment.lstat()):
            refused = "Unexpected exchange result; inspect"
            raise RuntimeError(refused)
        if restore:
            os.unlink(SAVED, dir_fd=fd)
            os.fsync(fd)
    finally:
        os.close(fd)
    subprocess.run(["/usr/bin/systemctl", "daemon-reload"], check=True, timeout=10)
