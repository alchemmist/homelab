"""Persist immutable, per-object staging evidence outside the object tree."""

import hashlib
import json
import os
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path

STAGING_FIELDS = 4
CONFLICTING_STAGING_EVIDENCE = "conflicting staging evidence"


def _path(directory: Path, key: str) -> Path:
    """Keep one immutable record per logical key."""
    return directory / (hashlib.sha256(key.encode()).hexdigest() + ".json")


def verified_digest(
    directory: Path,
    dest: Path,
    key: str,
    size: int,
    etag: str,
    gate: Callable[[], None],
) -> str | None:
    """Accept only the requested version, rehashed locally under the live lease."""
    try:
        raw = _path(directory, key).read_bytes()
    except FileNotFoundError:
        return None
    saved = json.loads(raw)
    if (
        not isinstance(saved, list)
        or len(saved) != STAGING_FIELDS
        or saved[:3] != [key, size, etag]
    ):
        message = "stale staging receipt"
        raise ValueError(message)
    digest = hashlib.sha256()
    with os.fdopen(os.open(dest, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != size:
            message = "invalid staged file"
            raise ValueError(message)
        while chunk := stream.read(1024 * 1024):
            gate()
            digest.update(chunk)
    gate()
    if digest.hexdigest() != saved[3]:
        message = "staged content changed"
        raise ValueError(message)
    return digest.hexdigest()


def persist(directory: "str | Path", row: "tuple[str, int, str, str]") -> None:
    """Link one immutable per-object receipt row; conflicting bytes refuse the stage."""
    persist_evidence(Path(directory), row)


def persist_evidence(
    directory: Path, row: tuple[str, int, str, str] | tuple[str, int, str, str, str]
) -> None:
    """Store staging and destination records in separate caller-owned directories."""
    content = json.dumps(row, separators=(",", ":")).encode() + b"\n"
    target = _path(directory, row[0])
    with tempfile.NamedTemporaryFile(dir=directory) as tmp:
        tmp.write(content)
        tmp.flush()
        os.fsync(tmp.fileno())
        try:
            os.link(tmp.name, target)
        except FileExistsError:
            if target.read_bytes() != content:
                raise ValueError(CONFLICTING_STAGING_EVIDENCE) from None
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
