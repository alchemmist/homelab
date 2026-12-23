"""Explicit offline operator runner for verified snapshots, never a service startup hook."""

import argparse
import hashlib
import json
import os
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, override

if TYPE_CHECKING:
    from services.spi.backend.graph_backfill import digest, inventory, transfer
    from services.spi.backend.graph_checkpoints import GraphCheckpoints
    from services.spi.backend.s3_evidence import HTTPConnection, StoragePermanent, StorageTransient
else:
    from graph_backfill import digest, inventory, transfer
    from graph_checkpoints import GraphCheckpoints
    from s3_evidence import HTTPConnection, StoragePermanent, StorageTransient

_STOP = "SPI_GRAPH_MIGRATION_REFUSED"
_LIMIT = 4096
_DIRECTORY_MODE = 0o700
_FILE_MODE = 0o600


class ForwardedCheckpoints(GraphCheckpoints):
    """Keep the service Host and signature but dial only the trusted local tunnel."""

    @override
    def _connection(self, timeout: float) -> HTTPConnection:
        return HTTPConnection("127.0.0.1", 19000, timeout=timeout)


def _private(path: Path, *, directory: bool) -> None:
    """Require trusted operator paths outside the source snapshot."""
    info = path.lstat()
    if not path.is_absolute() or path.resolve(strict=True) != path or info.st_uid != os.getuid():
        raise ValueError(_STOP)
    if directory:
        if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != _DIRECTORY_MODE:
            raise ValueError(_STOP)
    elif (
        not stat.S_ISREG(info.st_mode)
        or stat.S_IMODE(info.st_mode) != _FILE_MODE
        or info.st_nlink != 1
        or info.st_size > _LIMIT
    ):
        raise ValueError(_STOP)


def _client(directory: Path) -> ForwardedCheckpoints:
    """Read only the dedicated machine credential and matching ownership journal."""
    _private(directory, directory=True)
    path = directory / "checkpoint-credentials.json"
    journal = directory / "checkpoint-journal.json"
    for item in (path, journal):
        _private(item, directory=False)
    record = json.loads(path.read_bytes())
    access, secret = record["access"], record["secret"]
    if (
        set(record) != {"access", "secret"}
        or not re.fullmatch("[a-f0-9]{32}", access)
        or not re.fullmatch("[a-f0-9]{64}", secret)
    ):
        raise ValueError(_STOP)
    if json.loads(journal.read_bytes()) != {access: hashlib.sha256(secret.encode()).hexdigest()}:
        raise ValueError(_STOP)
    return ForwardedCheckpoints(access, secret)


@dataclass(frozen=True)
class Request:
    """Explicit operator inputs, never credentials themselves."""

    source: Path
    receipt: Path
    pvc_uid: str
    revision: str
    snapshot_id: str
    mode: Literal["inventory", "copy", "verify"] = "inventory"
    identity: Path | None = None
    backup: Path | None = None


def run(request: Request) -> None:
    """Require an exclusive inventory receipt and a second matching tree before writes."""
    source, receipt = request.source, request.receipt
    revision, pvc_uid = request.revision, request.pvc_uid
    mode, identity, backup = request.mode, request.identity, request.backup
    _private(receipt.parent, directory=True)
    if not re.fullmatch("[a-f0-9]{40}", revision) or not re.fullmatch(
        r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", pvc_uid
    ):
        raise ValueError(_STOP)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", request.snapshot_id):
        raise ValueError(_STOP)
    _private(source, directory=True)
    if receipt.is_relative_to(source):
        raise ValueError(_STOP)
    items = inventory(source)
    expected = digest(items)
    summary = {
        "pvc_uid": pvc_uid,
        "snapshot_id": request.snapshot_id,
        "revision": revision,
        "sha256": expected,
        "objects": len(items),
        "bytes": sum(item.size for item in items),
    }
    if mode == "inventory":
        fd = os.open(receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(summary, stream)
            stream.flush()
            os.fsync(stream.fileno())
        return
    _private(receipt, directory=False)
    if (
        json.loads(receipt.read_bytes()) != summary
        or identity is None
        or mode not in ("copy", "verify")
    ):
        raise ValueError(_STOP)
    if mode == "copy":
        if backup is None:
            raise ValueError(_STOP)
        _private(backup, directory=True)
        if source.samefile(backup) or inventory(backup) != items:
            raise ValueError(_STOP)
    transfer(source, _client(identity), expected=expected, mode=mode)


def main() -> None:
    """No network without an explicit action and a prior private receipt."""
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--pvc-uid", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--snapshot-id", required=True)
    parser.add_argument("--mode", choices=("inventory", "copy", "verify"), default="inventory")
    parser.add_argument("--identity", type=Path)
    parser.add_argument("--backup", type=Path)
    args = parser.parse_args()
    try:
        run(Request(**vars(args)))
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RecursionError,
        OverflowError,
        StoragePermanent,
        StorageTransient,
    ):
        raise SystemExit(_STOP) from None
    sys.stdout.write(f"SPI graph migration step completed: {args.mode}\n")


if __name__ == "__main__":
    main()
