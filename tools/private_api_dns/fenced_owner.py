"""Local restart fence: persist a generation floor, never a DNS serving grant."""

import fcntl
import os
from pathlib import Path
import stat
import tempfile

from .renewal_owner import RenewalOwner
from .leased_source import readback


def initialize(root):
    """Explicit first commissioning only; never recreate a missing floor on startup."""
    root.mkdir(mode=0o700, exist_ok=False)
    with (root / "floor").open("x") as out:
        os.fchmod(out.fileno(), 0o600)
        out.write("0\n")
        out.flush()
        os.fsync(out.fileno())
    for directory in (root, root.parent):
        fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class FencedOwner:
    def __init__(self, root, pins):
        self._root = Path(root)
        self._fd = os.open(root, os.O_NOFOLLOW | os.O_RDONLY | os.O_DIRECTORY)
        try:
            info = os.fstat(self._fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("PRIVATE_STATE_REQUIRED")
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with os.fdopen(
                os.open(
                    "floor",
                    os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK,
                    dir_fd=self._fd,
                )
            ) as inp:
                info = os.fstat(inp.fileno())
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.getuid()
                    or info.st_mode & 0o077
                ):
                    raise ValueError("INVALID_FLOOR_FILE")
                raw = inp.read(32)
                floor = int(raw)
                if floor < 0 or floor >= 2**63 or raw != f"{floor}\n":
                    raise ValueError("INVALID_GENERATION_FLOOR")
            self._boot_floor = self._floor = floor
            self._owner = RenewalOwner(pins)
        except BaseException:
            self.close()
            raise

    def close(self):
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def _open(self):
        if self._fd is None:
            raise ValueError("OWNER_CLOSED")

    def begin(self, generation):
        self._open()
        if (
            type(generation) is not int
            or not self._boot_floor < generation < 2**63
            or generation < self._floor
        ):
            raise ValueError("STALE_GENERATION")
        if generation > self._floor:
            with tempfile.TemporaryDirectory(dir=self._root) as d:
                tmp = Path(d) / "next"
                fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(fd, "w") as f:
                    f.write(f"{generation}\n")
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self._root / "floor")
                os.fsync(self._fd)
            self._floor = generation
        return self._owner.begin(generation)

    def record(self, *args):
        self._open()
        return self._owner.record(*args)

    def commit(self, nonce, stage, query=readback):
        self._open()
        return self._owner.commit(nonce, stage, query)

    def current(self):
        self._open()
        return self._owner.current()
