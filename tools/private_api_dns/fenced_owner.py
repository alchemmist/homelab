"""Local restart fence: persist a generation floor, never a DNS serving grant."""

import fcntl
import hashlib
import re
import os
from pathlib import Path
import stat
import tempfile

from .renewal_owner import RenewalOwner
from .leased_source import readback


def _encode_floor(floor):
    body = f"socrat-private-api-floor-v1:{floor}".encode("ascii")
    return body + b":" + hashlib.sha256(body).hexdigest().encode("ascii") + b"\n"


def _decode_floor(raw):
    match = re.fullmatch(
        rb"socrat-private-api-floor-v1:(0|[1-9][0-9]{0,18}):[a-f0-9]{64}\n", raw
    )
    if match is None:
        raise ValueError("INVALID_GENERATION_FLOOR")
    floor = int(match[1])
    if floor >= 2**63 or raw != _encode_floor(floor):
        raise ValueError("INVALID_GENERATION_FLOOR")
    return floor


def initialize(root):
    """Explicit first commissioning only; never recreate a missing floor on startup."""
    root.mkdir(mode=0o700, exist_ok=False)
    with (root / "floor").open("xb") as out:
        os.fchmod(out.fileno(), 0o600)
        out.write(_encode_floor(0))
        out.flush()
        os.fsync(out.fileno())
    for directory in (root, root.parent):
        fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class FencedOwner:
    def __init__(self, root, pins, *, anchor=None):
        self._anchor = anchor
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
                ),
                "rb",
            ) as inp:
                info = os.fstat(inp.fileno())
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.getuid()
                    or info.st_mode & 0o077
                ):
                    raise ValueError("INVALID_FLOOR_FILE")
                floor = _decode_floor(inp.read(129))
            if anchor is not None:
                anchor.check(floor)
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
        try:
            if self._anchor is not None:
                if generation > self._floor:
                    self._anchor.advance(self._floor, generation)
                else:
                    self._anchor.check(self._floor)
            if generation > self._floor:
                with tempfile.TemporaryDirectory(dir=self._root) as d:
                    tmp = Path(d) / "next"
                    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    with os.fdopen(fd, "wb") as f:
                        f.write(_encode_floor(generation))
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp, self._root / "floor")
                    os.fsync(self._fd)
                self._floor = generation
        except BaseException:
            self.close()
            raise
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
