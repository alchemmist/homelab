#!/usr/bin/env python3
"""Forced-command SSH receiver: append-only dated n8n archives, no remote shell."""

import datetime
import gzip
import hashlib
import os
import sys
import tarfile
import uuid
from pathlib import Path

MIN_ARCHIVE_BYTES = 32


def main() -> None:
    """Receive one archive and publish it.

    The gzip CRC is fully validated before publishing,
    remote paths are never extracted, and publication is
    atomic, only after successful transfer and archive
    validation.
    """
    os.umask(0o077)
    if os.environ.get("SSH_ORIGINAL_COMMAND", "") not in ("", "receive-n8n-backup"):
        msg = "unsupported command"
        raise SystemExit(msg)
    directory = Path.home() / "backups/n8n"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    name = (
        "n8n-"
        + datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ-")
        + uuid.uuid4().hex[:12]
        + ".tar.gz"
    )
    partial = directory / (name + ".partial")
    digest = hashlib.sha256()
    size = 0
    try:
        with partial.open("xb") as out:
            while chunk := sys.stdin.buffer.read(1024 * 1024):
                size += len(chunk)
                if size > 2 * 1024**3:
                    msg = "archive exceeds 2 GiB limit"
                    raise ValueError(msg)
                out.write(chunk)
                digest.update(chunk)
            out.flush()
            os.fsync(out.fileno())
        if size < MIN_ARCHIVE_BYTES:
            msg = "empty/truncated archive"
            raise ValueError(msg)
        with gzip.open(partial, "rb") as compressed:
            expanded = 0
            while chunk := compressed.read(1024 * 1024):
                expanded += len(chunk)
                if expanded > 4 * 1024**3:
                    msg = "expanded archive exceeds limit"
                    raise ValueError(msg)
        with tarfile.open(partial, "r:gz") as archive:
            names = {m.name.removeprefix("./") for m in archive.getmembers()}
            if not {"data/database.sqlite", "manifest.json", "encryption-key"} <= names:
                msg = "missing recovery state"
                raise ValueError(msg)
        partial.rename(directory / name)
        with (directory / (name + ".sha256")).open("x") as out:
            out.write(digest.hexdigest() + "  " + name + "\n")
        print(name, size, digest.hexdigest())
    finally:
        partial.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
