"""Persist immutable, per-object staging evidence outside the object tree."""

import hashlib
import json
import os
import tempfile
from pathlib import Path

CONFLICTING_STAGING_EVIDENCE = "conflicting staging evidence"


def persist(directory: "str | Path", row: "tuple[str, int, str, str]") -> None:
    """Link one immutable per-object receipt row; conflicting bytes refuse the stage."""
    directory = Path(directory)
    key, size, etag, sha256 = row
    content = json.dumps([key, size, etag, sha256], separators=(",", ":")).encode() + b"\n"
    target = directory / (hashlib.sha256(key.encode()).hexdigest() + ".json")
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
