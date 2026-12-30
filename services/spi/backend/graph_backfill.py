"""Read-only graph spool inventory and digest-fenced transfer to a supplied private client."""

import datetime
import hashlib
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from services.spi.backend.graph_checkpoints import GraphCheckpoints, validate_checkpoint
    from services.spi.backend.graph_contract import MAX_PNG_BYTES
else:
    from graph_checkpoints import validate_checkpoint
    from graph_contract import MAX_PNG_BYTES

_CAPTURE = "capture.json"
_CAPTURE_LIMIT = 65536
_STOP = "GRAPH_BACKFILL_REFUSED"


@dataclass(frozen=True)
class Entry:
    """Immutable inventory metadata, never the source bytes."""

    event: str
    render: str | None
    collected: str | None
    size: int
    sha256: str


@contextmanager
def _open(parent: int | None, name: str, *, directory: bool) -> Iterator[int]:
    """Pin a service-owned inode without following links or changing permissions."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(name, flags | (os.O_DIRECTORY if directory else 0), dir_fd=parent)
    try:
        info = os.fstat(fd)
        if parent is not None and info.st_dev != os.fstat(parent).st_dev:
            raise ValueError(_STOP)
        if info.st_uid != os.getuid() or info.st_mode & 0o007:
            raise ValueError(_STOP)
        if info.st_mode & 0o070 and info.st_gid != os.getegid():
            raise ValueError(_STOP)
        if not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
            raise ValueError(_STOP)
        yield fd
        after = os.fstat(fd)
        if (info.st_ctime_ns, info.st_mtime_ns, info.st_size) != (
            after.st_ctime_ns,
            after.st_mtime_ns,
            after.st_size,
        ):
            raise ValueError(_STOP)
    finally:
        os.close(fd)


def _read(folder: int, event: str, name: str) -> tuple[Entry, bytes]:
    """Snapshot exactly one bounded object, retaining the worker's mtime conversion."""
    render = None if name == _CAPTURE else name.removesuffix(".png")
    if render is not None and not re.fullmatch(r"[a-f0-9]{64}\.png", name):
        raise ValueError(_STOP)
    limit = _CAPTURE_LIMIT if render is None else MAX_PNG_BYTES
    with _open(folder, name, directory=False) as fd:
        info = os.fstat(fd)
        if not 0 < info.st_size <= limit:
            raise ValueError(_STOP)
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(limit + 1)
        if len(data) != info.st_size:
            raise ValueError(_STOP)
        collected = (
            None
            if render is None
            else datetime.datetime.fromtimestamp(info.st_mtime, datetime.UTC).isoformat()
        )
        validate_checkpoint(data, collected)
        return Entry(event, render, collected, len(data), hashlib.sha256(data).hexdigest()), data


def _scan(root: int) -> Iterator[tuple[Entry, bytes]]:
    """Reject unknown entries; admit capture-only events and process captures first."""
    with os.scandir(root) as listing:
        events = sorted(entry.name for entry in listing)
    for event in events:
        if not re.fullmatch("[0-9a-f]{64}", event):
            raise ValueError(_STOP)
        with _open(root, event, directory=True) as folder:
            with os.scandir(folder) as listing:
                files = {entry.name for entry in listing}
            if _CAPTURE not in files:
                raise ValueError(_STOP)
            files.remove(_CAPTURE)
            for name in [_CAPTURE, *sorted(files)]:
                yield _read(folder, event, name)


def digest(entries: list[Entry]) -> str:
    """Bind sorted event/render pairs, exact timestamps, lengths and content hashes."""
    result = hashlib.sha256(b"spi-checkpoints/v1\n")
    for item in entries:
        row = f"{item.event}:{item.render}:{item.collected}:{item.size}:{item.sha256}\n"
        result.update(row.encode("ascii"))
    return result.hexdigest()


def inventory(path: Path) -> list[Entry]:
    """Validate the entire local tree before contacting object storage."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError(_STOP)
    with _open(None, str(path), directory=True) as root:
        entries = [item for item, _ in _scan(root)]
    if not entries:
        raise ValueError(_STOP)
    return entries


def transfer(
    path: Path, client: "GraphCheckpoints", *, expected: str, mode: Literal["copy", "verify"]
) -> None:
    """Compare a fresh inventory, recheck every source and require exact independent reads."""
    entries = inventory(path)
    if mode not in ("copy", "verify") or digest(entries) != expected:
        raise ValueError(_STOP)
    with _open(None, str(path), directory=True) as root:
        remaining = iter(entries)
        for item, data in _scan(root):
            if next(remaining, None) != item:
                raise ValueError(_STOP)
            if mode == "copy":
                client.save(item.event, item.render, data, item.collected)
            if client.load(item.event, item.render) != (data, item.collected):
                raise ValueError(_STOP)
    if next(remaining, None) is not None or inventory(path) != entries:
        raise ValueError(_STOP)
