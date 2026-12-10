"""Local restart fence: persist a generation floor, never a DNS serving grant."""

import fcntl
import hashlib
import os
import re
import secrets
import stat
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast
from weakref import WeakSet, finalize

from .lease_clock import boot_elapsed
from .leased_source import readback
from .renewal_owner import RenewalOwner

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from typing import Protocol

    class _Anchor(Protocol):
        """Anchor seam: any two-method check/advance floor ledger."""

        def check(self, expected: int) -> object: ...

        def advance(self, previous: int, next_floor: int) -> object: ...

    from .lease import Lease

FLOOR_MAX_GENERATION = 2**63
TAKEOVER_DRAIN_SECONDS = 60


_open_owners: "WeakSet[FencedOwner]" = WeakSet()


def _drop_inherited_descriptors() -> None:
    """Close child copies without unlocking the parent's shared file description."""
    for owner in tuple(_open_owners):
        owner.close()


os.register_at_fork(after_in_child=_drop_inherited_descriptors)


def _encode_floor(floor: int) -> bytes:
    """Encode one generation floor with its reviewed checksum line."""
    body = f"socrat-private-api-floor-v1:{floor}".encode("ascii")
    return body + b":" + hashlib.sha256(body).hexdigest().encode("ascii") + b"\n"


def _decode_floor(raw: bytes) -> int:
    """Decode and re-verify one generation floor line."""
    match = re.fullmatch(rb"socrat-private-api-floor-v1:(0|[1-9][0-9]{0,18}):[a-f0-9]{64}\n", raw)
    if match is None:
        msg = "INVALID_GENERATION_FLOOR"
        raise ValueError(msg)
    floor = int(match[1])
    if floor >= FLOOR_MAX_GENERATION or raw != _encode_floor(floor):
        msg = "INVALID_GENERATION_FLOOR"
        raise ValueError(msg)
    return floor


def _read_floor(directory_fd: int) -> int:
    """Read the floor through a no-follow, owner-checked directory fd."""
    with os.fdopen(
        os.open(
            "floor",
            os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK,
            dir_fd=directory_fd,
        ),
        "rb",
    ) as inp:
        info = os.fstat(inp.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            msg = "INVALID_FLOOR_FILE"
            raise ValueError(msg)
        return _decode_floor(inp.read(129))


def initialize(root: "str | Path") -> None:
    """Explicit first commissioning only; never recreate a missing floor on startup."""
    root = Path(root) if isinstance(root, str) else root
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
    """Hold the exclusive local fence around the in-memory renewal owner."""

    def __init__(
        self,
        root: "str | Path",
        pins: "Mapping[str, bytes]",
        *,
        anchor: "_Anchor | None" = None,
        clock: "Callable[[], float] | None" = None,
    ) -> None:
        """Open the exclusive owner lock on a private, owner-checked directory.

        The clock probe is called once up front: it fails before touching either
        store if this platform lacks the clock source.
        """
        if clock is None:
            clock = boot_elapsed if anchor is not None else time.monotonic
        clock()
        self._clock = clock
        self._not_before: float | None = None
        self._eligible_nonce: str | None = None
        self._anchor = anchor
        self._root = Path(root)
        self._pid = os.getpid()
        self._fd: int | None = os.open(root, os.O_NOFOLLOW | os.O_RDONLY | os.O_DIRECTORY)
        try:
            self._release_fd = finalize(self, os.close, self._fd)
        except BaseException:
            os.close(self._fd)
            raise
        try:
            _open_owners.add(self)
            info = os.fstat(self._fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                msg = "PRIVATE_STATE_REQUIRED"
                raise ValueError(msg)
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            floor = _read_floor(self._fd)
            if anchor is not None:
                anchor.check(floor)
            self._boot_floor = self._floor = floor
            self._owner = RenewalOwner(pins, clock)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        """Release the exclusive directory lock exactly once."""
        if self._fd is not None:
            self._release_fd()
            self._fd = None
            _open_owners.discard(self)

    def _open(self) -> None:
        """Refuse forked, closed, moved or locally drifted owners."""
        if os.getpid() != self._pid:
            msg = "OWNER_PROCESS_CHANGED"
            raise ValueError(msg)
        if self._fd is None:
            msg = "OWNER_CLOSED"
            raise ValueError(msg)
        try:
            if not os.path.samestat(os.fstat(self._fd), self._root.lstat()):
                msg = "OWNER_DIRECTORY_CHANGED"
                raise ValueError(msg)
            if _read_floor(self._fd) != self._floor:
                msg = "LOCAL_FLOOR_DRIFT"
                raise ValueError(msg)
        except (OSError, ValueError):
            self.close()
            raise

    def begin(self, generation: int) -> str:
        """Advance the persisted floor and begin one bound challenge round.

        A prior owner may still serve its entire last admitted round, so
        takeover arms a drain window on the first advance; the round start
        binds BEFORE the read so a paused caller cannot create a long-lived
        old challenge after a newer writer advances.
        """
        self._open()
        if (
            type(generation) is not int
            or not self._boot_floor < generation < FLOOR_MAX_GENERATION
            or generation < self._floor
        ):
            msg = "STALE_GENERATION"
            raise ValueError(msg)
        try:
            if self._anchor is not None:
                if generation > self._floor:
                    self._anchor.advance(self._floor, generation)
                    if self._not_before is None:
                        self._not_before = self._clock() + TAKEOVER_DRAIN_SECONDS
                else:
                    self._anchor.check(self._floor)
            if generation > self._floor:
                self._open()
                tmp = ".floor-" + secrets.token_hex(16)
                fd = os.open(
                    tmp,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                    0o600,
                    dir_fd=cast("int", self._fd),
                )
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(_encode_floor(generation))
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(
                        tmp,
                        "floor",
                        src_dir_fd=cast("int", self._fd),
                        dst_dir_fd=cast("int", self._fd),
                    )
                except BaseException:
                    os.unlink(tmp, dir_fd=cast("int", self._fd))
                    raise
                os.fsync(cast("int", self._fd))
                self._floor = generation
                self._open()
            started = self._clock()
            nonce = self._owner.begin(generation)
            if self._anchor is not None:
                self._anchor.check(generation)
            self._open()
            self._eligible_nonce = (
                nonce if self._not_before is None or started >= self._not_before else None
            )
            nonce2 = nonce
        except BaseException:
            self.close()
            raise
        else:
            return nonce2

    def record(self, nonce: str, witness: str, ready: "dict[str, bool]", signature: bytes) -> None:
        """Defer one signed report into the pending round behind this fence."""
        self._open()
        self._owner.record(nonce, witness, ready, signature)

    def commit(
        self,
        nonce: str,
        stage: int,
        query: "Callable[[int, str], tuple[str, ...]]" = readback,
    ) -> bool:
        """Commit through a re-opened fence; anchor takeover needs a fresh round."""
        self._open()
        if self._anchor is not None and self._eligible_nonce != nonce:
            msg = "TAKEOVER_REQUIRES_FRESH_POST_DRAIN_ROUND"
            raise ValueError(msg)

        def checked_readback(port: int, kind: str) -> "tuple[str, ...]":
            answer = query(port, kind)
            self._open()
            return answer

        def validate(generation: int) -> None:
            try:
                if self._anchor is not None:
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

    def current(self) -> "Lease | None":
        """Return the live lease granted behind this fence, if any."""
        self._open()
        return self._owner.current()
