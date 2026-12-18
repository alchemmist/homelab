"""Provision only the private SPI checkpoint principal; run with python -m."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from scripts.rustfs import bootstrap as base

NAME = "spi-checkpoints"
RESOURCE = "arn:aws:s3:::spi-evidence/spi-checkpoints/v1/*"
POLICY = {
    "Version": "2012-10-17",
    "Statement": [
        {"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject"], "Resource": [RESOURCE]}
    ],
}
STOP = "Checkpoint identity refused; inspect private state. No automatic retry."


def _principal(directory: Path, occupied: set[str], *, existing: bool) -> base.AccessSecret:
    """Record fresh machine credentials before any mutation; never adopt an existing policy."""
    path = directory / "checkpoint-credentials.json"
    if not path.exists():
        if existing or (directory / "checkpoint-journal.json").exists():
            raise ValueError(STOP)
        fresh = {"access": os.urandom(16).hex(), "secret": os.urandom(32).hex()}
        if fresh["access"] in occupied:
            raise ValueError(STOP)
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(fresh, stream)
            stream.flush()
            os.fsync(stream.fileno())
    base.private(path)
    record: base.AccessSecret = json.loads(path.read_text())
    if (
        set(record) != {"access", "secret"}
        or not re.fullmatch("[0-9a-f]{32}", record["access"])
        or not re.fullmatch("[0-9a-f]{64}", record["secret"])
    ):
        raise ValueError(STOP)
    return record


def _check_policy(mc: base.Command, tmp: Path) -> None:
    """Verify the complete policy, not just its name."""
    path = tmp / "checkpoint-readback.json"
    mc("admin", "policy", "info", "store", NAME, "--policy-file", str(path))
    if base.read_policy(path, NAME) != base.canonical_policy(POLICY):
        raise ValueError(STOP)


def _attached(mc: base.Command, access: str, policy: str = NAME) -> bool:
    """Only a single enabled direct binding is admissible."""
    (row,) = mc("admin", "user", "info", "store", access)
    if (
        row.get("memberOf")
        or row.get("userStatus") != "enabled"
        or row.get("policyName", "") not in ("", policy)
    ):
        raise ValueError(STOP)
    return row.get("policyName") == policy


def _journal(directory: Path, identity: base.AccessSecret, *, exists: bool) -> bool:
    """Bind access and secret before creation, never adopt or rotate."""
    access = identity["access"]
    ownership = {access: hashlib.sha256(identity["secret"].encode()).hexdigest()}
    journal = directory / "checkpoint-journal.json"
    if base.load_ownership_journal(journal, ownership) is None:
        if exists:
            raise ValueError(STOP)
        fd = os.open(journal, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as output:
            json.dump(ownership, output)
            output.flush()
            os.fsync(output.fileno())
        return True
    return False


def _foundation(
    mc: base.Command, directory: Path, creds: base.Credentials, users: set[str]
) -> set[str]:
    """Require both journaled identities to have exactly their original direct policy."""
    intended = {
        creds[role]["access"]: hashlib.sha256(creds[role]["secret"].encode()).hexdigest()
        for role in ("reader", "writer")
    }
    if base.load_ownership_journal(directory / "bootstrap-journal.json", intended) is None:
        raise ValueError(STOP)
    for role in ("reader", "writer"):
        access = creds[role]["access"]
        if access not in users or not _attached(mc, access, "spi-" + role):
            raise ValueError(STOP)
    return set(intended)


def reconcile(mc: base.Command, tmp: Path, directory: Path, creds: base.Credentials) -> None:
    """Require an intact private foundation; never run its create or repair paths."""
    users = {row["accessKey"] for row in mc("admin", "user", "list", "store")}
    policies = {row["policy"] for row in mc("admin", "policy", "list", "store")}
    if not base.POLICIES.keys() <= policies:
        raise ValueError(STOP)
    base.require_private_bucket(mc)
    base.verify_existing_policies(mc, tmp, policies)
    intended = _foundation(mc, directory, creds, users)
    identity = _principal(directory, users, existing=NAME in policies)
    access = identity["access"]
    if access in {*intended, creds["root"]["access"]} or identity["secret"] in {
        creds[r]["secret"] for r in ("root", "reader", "writer")
    }:
        raise ValueError(STOP)
    create = _journal(directory, identity, exists=NAME in policies or access in users)
    if not create:
        if NAME not in policies or access not in users or not _attached(mc, access):
            raise ValueError(STOP)
        _check_policy(mc, tmp)
        return
    path = tmp / "checkpoint.json"
    path.write_text(json.dumps(POLICY))
    mc("admin", "policy", "create", "store", NAME, str(path))
    _check_policy(mc, tmp)
    mc(
        "admin",
        "user",
        "add",
        "store",
        stdin=(access + "\n" + identity["secret"] + "\n").encode(),
    )
    if _attached(mc, access):
        raise ValueError(STOP)
    mc("admin", "policy", "attach", "store", NAME, "--user", access)
    if not _attached(mc, access):
        raise ValueError(STOP)


def main() -> None:
    """Default to a no-I/O plan. Only explicit apply uses the reviewed local forward."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--credentials", type=Path, required=True)
    parser.add_argument("--mc", type=Path, required=True)
    parser.add_argument("--mc-sha256", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if not args.apply:
        print("Plan only: one private SPI checkpoint identity and prefix policy; no requests.")
        return
    os.umask(0o077)
    directory = args.credentials.parent
    base.private_directory(directory)
    base.private(args.credentials)
    if (
        not args.mc.is_absolute()
        or hashlib.sha256(args.mc.read_bytes()).hexdigest() != args.mc_sha256
    ):
        raise ValueError(STOP)
    creds: base.Credentials = json.loads(args.credentials.read_text())
    base.validate_credentials(creds)
    with tempfile.TemporaryDirectory(prefix="checkpoint-iam-") as temp:
        alias = {
            "url": creds["endpoint"],
            "accessKey": creds["root"]["access"],
            "secretKey": creds["root"]["secret"],
            "api": "S3v4",
            "path": "on",
        }
        Path(temp, "config.json").write_text(
            json.dumps({"version": "10", "aliases": {"store": alias}})
        )

        def mc(*args_mc: str, stdin: bytes | None = None) -> list[base.CommandRow]:
            return base.run(str(args.mc), temp, list(args_mc), stdin)

        reconcile(mc, Path(temp), directory, creds)
    print("Checkpoint binding verified. Test data-plane isolation before activation.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        raise SystemExit(STOP) from None
