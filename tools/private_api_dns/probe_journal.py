"""Create at most once per regional journal; resume by readback, never by approval."""

import argparse
import base64
import json
import os
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

from tools.private_api_dns.probe_csr import REGIONS, manifest
from tools.private_api_dns.probe_slot import inspect


def private_dir(path: Path) -> None:
    """Refuse any journal directory that is not private to this user."""
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        msg = "PRIVATE_JOURNAL_DIRECTORY_REQUIRED"
        raise ValueError(msg)


def sync_dir(path: Path) -> None:
    """Fsync the directory entry itself for durable publication."""
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def persist(path: Path, value: bytes) -> None:
    """Publish a complete fsynced receipt without overwriting an existing one."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(value)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.link(tmp.name, path)
            sync_dir(path.parent)
        finally:
            Path(tmp.name).unlink()


def submit(
    root: Path,
    region: str,
    pem: bytes,
    create: "Callable[[Mapping[str, object]], Mapping[str, object]]",
) -> str:
    """Reserve locally before the network call. An uncertain result requires review."""
    req = manifest(region, pem)
    private_dir(root)
    slot = root / region
    slot.mkdir(mode=0o700, exist_ok=False)
    sync_dir(root)
    spec_bytes = cast("str", cast("Mapping[str, object]", req["spec"])["request"])
    persist(slot / "request.pem", base64.b64decode(spec_bytes, validate=True))
    result = create(req)
    uid = cast("str", cast("Mapping[str, object]", result["metadata"])["uid"])
    state = inspect(region, pem, result, uid)
    persist(slot / "uid", uid.encode())
    return state


def resume(
    root: Path,
    region: str,
    get: "Callable[[str], Mapping[str, object]]",
) -> str:
    """Only GET the fixed slot; require both the original request and receipt UID."""
    if region not in REGIONS:
        msg = "INVALID_REGION"
        raise ValueError(msg)
    private_dir(root)
    slot = root / region
    private_dir(slot)
    if not (slot / "uid").is_file():
        msg = "CREATE_OUTCOME_UNKNOWN"
        raise ValueError(msg)
    pem = (slot / "request.pem").read_bytes()
    uid = (slot / "uid").read_text()
    req = manifest(region, pem)
    meta = cast("Mapping[str, object]", req["metadata"])
    return inspect(region, pem, get(cast("str", meta["name"])), uid)


def kube(*args: str, body: "Mapping[str, object] | None" = None) -> "Mapping[str, object]":
    """One reviewed kubectl call against the pinned API server endpoint."""
    result = subprocess.run(
        [
            "kubectl",
            "--context",
            "Socrat",
            "--server=https://10.250.0.1:6443",
            "--tls-server-name=api.socrat.alchemmist.xyz",
            "--request-timeout=8s",
            *args,
            "-o",
            "json",
        ],
        input=json.dumps(body).encode() if body is not None else None,
        capture_output=True,
        timeout=12,
        check=True,
    )
    return cast("Mapping[str, object]", json.loads(result.stdout))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("region", choices=REGIONS)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("submit").add_argument("csr", type=Path)
    sub.add_parser("status")
    args = parser.parse_args()
    if args.action == "submit":
        print(
            submit(
                args.root,
                args.region,
                args.csr.read_bytes(),
                lambda req: kube("create", "-f", "-", body=req),
            )
        )
    else:
        print(resume(args.root, args.region, lambda name: kube("get", "csr", name)))
