"""Local restart fence: persist a generation floor, never a DNS serving grant."""

import fcntl
import hashlib
import re
import os
from pathlib import Path
import stat
import secrets
import time
from weakref import WeakSet, finalize

from .lease_clock import boot_elapsed
from .renewal_owner import RenewalOwner
from .leased_source import readback


_open_owners = WeakSet()


def _drop_inherited_descriptors():
    """Close child copies without unlocking the parent's shared file description."""
    for owner in tuple(_open_owners):
        owner.close()


os.register_at_fork(after_in_child=_drop_inherited_descriptors)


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


def _read_floor(directory_fd):
    with os.fdopen(
        os.open(
            "floor",
            os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK,
            dir_fd=directory_fd,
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
        return _decode_floor(inp.read(129))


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
    def __init__(self, root, pins, *, anchor=None, clock=None):
        if clock is None:
            clock = boot_elapsed if anchor is not None else time.monotonic
        clock()  # Fail before touching either store if this platform lacks the clock.
        self._clock = clock
        self._not_before = None
        self._eligible_nonce = None
        self._anchor = anchor
        self._root = Path(root)
        self._pid = os.getpid()
        self._fd = os.open(root, os.O_NOFOLLOW | os.O_RDONLY | os.O_DIRECTORY)
        try:
            self._release_fd = finalize(self, os.close, self._fd)
        except BaseException:
            os.close(self._fd)
            raise
        try:
            _open_owners.add(self)
            info = os.fstat(self._fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("PRIVATE_STATE_REQUIRED")
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            floor = _read_floor(self._fd)
            if anchor is not None:
                anchor.check(floor)
            self._boot_floor = self._floor = floor
            self._owner = RenewalOwner(pins, clock)
        except BaseException:
            self.close()
            raise

    def close(self):
        if self._fd is not None:
            self._release_fd()
            self._fd = None
            _open_owners.discard(self)

    def _open(self):
        if os.getpid() != self._pid:
            raise ValueError("OWNER_PROCESS_CHANGED")
        if self._fd is None:
            raise ValueError("OWNER_CLOSED")
        try:
            if not os.path.samestat(os.fstat(self._fd), self._root.lstat()):
                raise ValueError("OWNER_DIRECTORY_CHANGED")
            if _read_floor(self._fd) != self._floor:
                raise ValueError("LOCAL_FLOOR_DRIFT")
        except (OSError, ValueError):
            self.close()
            raise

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
                    if self._not_before is None:
                        # A prior owner may still serve its entire last admitted round.
                        self._not_before = self._clock() + 60
                else:
                    self._anchor.check(self._floor)
            if generation > self._floor:
                self._open()
                tmp = ".floor-" + secrets.token_hex(16)
                fd = os.open(
                    tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=self._fd
                )
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(_encode_floor(generation))
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp, "floor", src_dir_fd=self._fd, dst_dir_fd=self._fd)
                except BaseException:
                    os.unlink(tmp, dir_fd=self._fd)
                    raise
                os.fsync(self._fd)
                self._floor = generation
                self._open()
            started = self._clock()
            nonce = self._owner.begin(generation)
            if self._anchor is not None:
                # Bind the round start BEFORE the read: a paused caller cannot
                # create a long-lived old challenge after a newer writer advances.
                self._anchor.check(generation)
            self._open()
            self._eligible_nonce = (
                nonce
                if self._not_before is None or started >= self._not_before
                else None
            )
            return nonce
        except BaseException:
            self.close()
            raise

    def record(self, *args):
        self._open()
        return self._owner.record(*args)

    def commit(self, nonce, stage, query=readback):
        self._open()
        if self._anchor is not None and self._eligible_nonce != nonce:
            raise ValueError("TAKEOVER_REQUIRES_FRESH_POST_DRAIN_ROUND")

        def checked_readback(port, kind):
            answer = query(port, kind)
            self._open()
            return answer

        def validate(generation):
            try:
                self._anchor.check(generation)
                self._open()
            except BaseException:
                self.close()
                raise

        return self._owner.commit(
            nonce,
            stage,
            checked_readback,
            validate=validate if self._anchor is not None else None,
        )

    def current(self):
        self._open()
        return self._owner.current()
