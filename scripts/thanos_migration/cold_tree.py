"""Stream one stopped RustFS tree between isolated workers on an authenticated channel."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path
    from typing import BinaryIO

CHUNK = 1024**2
HEADER = 8192
MAX_ENTRIES = 50000
MAX_BYTES = 250 * 1024**3
INVALID = "cold tree contract violation"


def require(*, valid: bool) -> None:
    """Stop without attempting to replace or clean up uncertain data."""
    if not valid:
        raise ValueError(INVALID)


@dataclass(frozen=True)
class Entry:
    """Canonical metadata for a directory or a single-link regular file."""

    name: str
    size: int
    modified: int
    label: str = ""

    @property
    def directory(self) -> bool:
        """Use a negative size exclusively for directories."""
        return self.size == -1

    def encode(self) -> bytes:
        """Bind every field to the stream digest, including the root entry."""
        return (
            json.dumps(
                [self.name, self.size, self.modified, self.label],
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode()
            + b"\n"
        )

    @classmethod
    def parse(cls, line: bytes) -> Entry:
        """Reject noncanonical names, types and encodings before path construction."""
        require(valid=0 < len(line) <= HEADER)
        fields = json.loads(line)
        require(valid=isinstance(fields, list) and len(fields) == FIELD_COUNT)
        name, size, modified, label = fields
        require(valid=isinstance(label, str))
        require(valid=isinstance(name, str) and type(size) is int and type(modified) is int)
        require(valid=-1 <= size <= MAX_BYTES and modified >= 0)
        require(
            valid="\x00" not in name
            and (name == "." or not {"", ".", ".."}.intersection(name.split("/")))
        )
        entry = cls(name, size, modified, label)
        require(valid=entry.encode() == line)
        return entry


FIELD_COUNT = 4


def inspect(root: Path, guard: Callable[[], bool]) -> list[Entry]:
    """Inventory only the observed homogeneous RustFS layout, never following links."""
    device = root.lstat().st_dev
    result: list[Entry] = []
    pending = [root]
    total = 0
    while pending:
        require(valid=guard() is True)
        path = pending.pop()
        info = path.lstat()
        require(
            valid=info.st_dev == device
            and info.st_uid == os.geteuid()
            and info.st_gid == os.getegid()
        )
        attrs = os.listxattr(path, follow_symlinks=False)
        require(valid=not attrs or attrs == ["security.selinux"])
        label = os.getxattr(path, "security.selinux", follow_symlinks=False).hex() if attrs else ""
        directory = stat.S_ISDIR(info.st_mode)
        require(valid=stat.S_IMODE(info.st_mode) == (0o755 if directory else 0o644))
        if directory:
            for child in path.iterdir():
                pending.append(child)
                require(valid=len(result) + len(pending) < MAX_ENTRIES)
        else:
            require(valid=stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
            total += info.st_size
        require(valid=len(result) + len(pending) < MAX_ENTRIES and total <= MAX_BYTES)
        entry = Entry(
            str(path.relative_to(root)), -1 if directory else info.st_size, info.st_mtime_ns, label
        )
        result.append(Entry.parse(entry.encode()))
    require(valid=result[0].directory and total > 0)
    return sorted(result, key=lambda item: (item.name != ".", item.name))


def chunks(source: BinaryIO, size: int, guard: Callable[[], bool]) -> Iterator[bytes]:
    """Bound memory and recheck admission even during large files."""
    while size > 0:
        require(valid=guard() is True)
        block = source.read(min(CHUNK, size))
        require(valid=bool(block) and len(block) <= size and guard() is True)
        size -= len(block)
        yield block


def digest(root: Path, guard: Callable[[], bool], stream: BinaryIO | None = None) -> str:
    """Hash framed metadata and all file bytes, optionally sending the same bytes."""
    index = inspect(root, guard)
    sha = hashlib.sha256(f"cold-tree-v1:{os.geteuid()}:{os.getegid()}\n".encode())

    def emit(block: bytes) -> None:
        sha.update(block)
        if stream is not None:
            require(valid=stream.write(block) == len(block))

    for entry in index:
        require(valid=guard() is True)
        emit(entry.encode())
        if not entry.directory:
            with (root / entry.name).open("rb") as source:
                for block in chunks(source, entry.size, guard):
                    emit(block)
                require(valid=source.read(1) == b"")
    require(valid=inspect(root, guard) == index)
    if stream is not None:
        trailer = b"=" + sha.hexdigest().encode() + b"\n"
        require(valid=stream.write(trailer) == len(trailer))
        stream.flush()
    require(valid=guard() is True)
    return sha.hexdigest()


def receive(
    root: Path,
    stream: BinaryIO,
    guard: Callable[[], bool],
    *,
    end_stream: Callable[[], None] | None = None,
) -> str:
    """Create a fresh tree, fsync, then independently read it back before acceptance."""
    require(valid=guard() is True)
    root.mkdir(mode=0o755)
    directories: dict[Path, int] = {}
    total = 0
    line = b""
    for number in range(MAX_ENTRIES + 1):
        require(valid=guard() is True)
        line = stream.readline(HEADER + 1)
        require(valid=guard() is True)
        if line.startswith(b"="):
            require(valid=stream.read(1) == b"" and total > 0)
            if end_stream is not None:
                end_stream()
            break
        require(valid=number < MAX_ENTRIES)
        entry = Entry.parse(line)
        path = root / entry.name
        if number == 0:
            require(valid=entry.name == "." and entry.directory)
        else:
            require(valid=path.parent in directories and entry.name != ".")
        if entry.directory:
            if number:
                path.mkdir(mode=0o755)
            path.chmod(0o755)
            directories[path] = entry.modified
        else:
            total += entry.size
            require(valid=total <= MAX_BYTES)
            with path.open("xb") as target:
                for block in chunks(stream, entry.size, guard):
                    require(valid=target.write(block) == len(block))
                target.flush()
                path.chmod(0o644)
                os.utime(path, ns=(entry.modified, entry.modified))
                os.fsync(target.fileno())
    for path, modified in reversed(directories.items()):
        require(valid=guard() is True)
        os.utime(path, ns=(modified, modified))
        sync_directory(path)
    sync_directory(root.parent)
    actual = digest(root, guard)
    require(valid=line == b"=" + actual.encode() + b"\n")
    return actual


def sync_directory(path: Path) -> None:
    """Persist child creation and directory timestamps before readback."""
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
