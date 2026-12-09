#!/usr/bin/env python3
"""Dedicated n8n binary-data bucket, user and policy reconciler for RustFS.

Explicit offline-configured bootstrap; never run by chart or Argo. Requires a
reviewed mc binary and a private credentials JSON (root credentials plus the
pre-generated n8n writer identity). No secrets on argv, stdout, inherited
environment, or child output. A dedicated NEW user, never the root or SPI
service accounts. Existing users/policies must match or reconciliation stops.

Shape (additive to the SPI bootstrap; independent journal):
- bucket    n8n-binary      (private, no anonymous access)
- policy    n8n-binary      (s3:GetObject, s3:PutObject on the bucket only)
- user      n8n             (the n8n deployment writer identity)

The rendered automation-namespace Secret is written next to the credentials
file for a manual explicit kubectl apply; nothing is printed.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypedDict

if TYPE_CHECKING:
    from collections.abc import Sequence

BUCKET = "n8n-binary"
POLICY_NAME = "n8n-binary"
IDENTITY_POLICY = {
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Action": ["s3:GetObject", "s3:PutObject"],
            "Resource": [f"arn:aws:s3:::{BUCKET}/*"],
        },
        {
            "Effect": "Allow",
            "Action": ["s3:ListBucket"],
            "Resource": [f"arn:aws:s3:::{BUCKET}"],
        },
    ],
}


class AccessSecret(TypedDict):
    """One machine identity's access key and secret."""

    access: str
    secret: str


class Credentials(TypedDict):
    """Parsed private credentials JSON with root and the n8n writer identity."""

    endpoint: str
    root: AccessSecret
    n8n: AccessSecret


class CommandRow(TypedDict, total=False):
    """Fields consumed from the mc JSON response records."""

    accessKey: str
    policy: str
    key: str
    status: str
    permission: str
    userStatus: str
    policyName: str
    memberOf: list[str] | None


class Command(Protocol):
    """Callable running one private mc request and returning parsed rows."""

    def __call__(self, *args: str, stdin: bytes | None = ...) -> list[CommandRow]:
        """Run one request and return its parsed JSON rows."""
        ...


class PolicyFormatError(ValueError):
    """A policy document carries fields or shapes outside the pinned contract."""


class CredentialFormatError(ValueError):
    """Machine credentials fall outside the private port-forward contract."""


class ReconcileStopError(ValueError):
    """Existing store state differs from the pinned contract; nothing was changed."""


MAX_RESPONSE_BYTES = 1024 * 1024
PRIVATE_FILE_MODE = 0o600
PRIVATE_DIRECTORY_UMASK = 0o077
PRIVATE_ADDRESS = "http" + "://127.0.0.1:19000"
STOP_MSG = "Bootstrap stopped safely; inspect private state; no secrets or response bodies printed."


def canonical_policy(document: object) -> dict[str, object]:
    """Compare policies by normalized statements, independent of ordering."""
    if not isinstance(document, dict) or set(document) - {"Version", "Statement", "Id"}:
        msg = "unexpected policy fields"
        raise PolicyFormatError(msg)
    statements = document.get("Statement")
    if isinstance(statements, dict):
        statements = [statements]
    if not isinstance(statements, list):
        msg = "invalid statements"
        raise PolicyFormatError(msg)
    normalized = []
    for statement in statements:
        if not isinstance(statement, dict) or set(statement) - {
            "Sid",
            "Effect",
            "Action",
            "Resource",
        }:
            msg = "unexpected policy grants/conditions"
            raise PolicyFormatError(msg)
        row: dict[str, object] = {"Effect": statement.get("Effect")}
        for field in ("Action", "Resource"):
            values = statement.get(field)
            if isinstance(values, str):
                values = [values]
            if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                msg = "invalid policy scope"
                raise PolicyFormatError(msg)
            row[field] = sorted(set(values))
        normalized.append(row)
    return {
        "Version": document.get("Version"),
        "Statement": sorted(normalized, key=lambda x: json.dumps(x, sort_keys=True)),
    }


def private_directory(path: Path) -> None:
    """Require a private, owned credentials directory."""
    s = path.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
        msg = "private owned directory required"
        raise ValueError(msg)


def private(path: Path) -> None:
    """Require a private, owned regular file."""
    s = path.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
        msg = "private owned regular credentials file required"
        raise ValueError(msg)


def run(mc: str, config: str, args: Sequence[str], stdin: bytes | None = None) -> list[CommandRow]:
    """Run one private mc request; no secrets on argv or stdout."""
    result = subprocess.run(
        [mc, "--config-dir", config, "--json", *args],
        input=stdin,
        capture_output=True,
        timeout=60,
        env={"PATH": os.defpath, "HOME": config, "LANG": "C"},
        check=False,
    )
    if result.returncode or len(result.stdout) > MAX_RESPONSE_BYTES:
        msg = "request failed; stop and inspect privately; no automatic retry"
        raise ValueError(msg)
    rows: list[CommandRow] = []
    decoder = json.JSONDecoder()
    text = result.stdout.decode().strip()
    while text:
        row, n = decoder.raw_decode(text)
        rows.append(row)
        text = text[n:].lstrip()
    if any(row.get("status") == "error" for row in rows):
        msg = "request failed"
        raise ValueError(msg)
    return rows


def validate_credentials(c: Credentials) -> None:
    """Fail unless the parsed credentials match the private port-forward contract."""
    if not isinstance(c, dict) or c.get("endpoint") != PRIVATE_ADDRESS:
        msg = "private port-forward required"
        raise CredentialFormatError(msg)
    for role in ("root", "n8n"):
        row = c.get(role)
        if not isinstance(row, dict):
            msg = "invalid credential"
            raise CredentialFormatError(msg)
        for key in ("access", "secret"):
            if not isinstance(row.get(key), str) or not re.fullmatch(
                r"[A-Za-z0-9_-]{16,128}", row[key]
            ):
                msg = "invalid credential"
                raise CredentialFormatError(msg)
    if c["root"]["access"] == c["n8n"]["access"]:
        msg = "separate identities and secrets required"
        raise CredentialFormatError(msg)


def load_journal(path: Path, intended: dict[str, str]) -> object:
    """Load the ownership journal unless absent."""
    if not path.exists():
        return None
    private(path)
    journal = json.loads(path.read_text())
    if journal != intended:
        msg = "machine credentials differ from ownership journal"
        raise ReconcileStopError(msg)
    return journal


def require_private_bucket(mc: Command) -> None:
    """Verify the binary-data bucket is absent of any anonymous access."""
    anonymous = mc("anonymous", "get", f"store/{BUCKET}")
    if not anonymous or anonymous[0].get("permission") != "private":
        msg = "private bucket verification failed; stop"
        raise ReconcileStopError(msg)


def verify_existing_policy(mc: Command, tmp: Path, policy_names: set[str]) -> None:
    """Require an existing pinned policy to match its pinned document.

    rustfs nests the document under "policy" next to
    bookkeeping fields, so compare the nested one. n8n's
    startup checkConnection issues a HeadBucket before the
    first object operation; deletions stay delegated to S3
    lifecycle.
    """
    if POLICY_NAME in policy_names:
        path = tmp / "n8n-binary.existing.json"
        mc("admin", "policy", "info", "store", POLICY_NAME, "--policy-file", str(path))
        actual = json.loads(path.read_text())
        if isinstance(actual, dict) and isinstance(actual.get("policy"), dict):
            actual = actual["policy"]
        if canonical_policy(actual) != canonical_policy(IDENTITY_POLICY):
            msg = "existing policy mismatch; no overwrite"
            raise ReconcileStopError(msg)


def verify_existing_user(mc: Command, journal: object, access: str, *, exists: bool) -> None:
    """Require an existing journaled user to match the pinned user contract."""
    if not exists:
        return
    if journal is None:
        msg = "existing user without ownership journal; no adoption"
        raise ReconcileStopError(msg)
    row = mc("admin", "user", "info", "store", access)[0]
    if (
        row.get("policyName", "") not in ("", POLICY_NAME)
        or row.get("memberOf")
        or row.get("userStatus") != "enabled"
    ):
        msg = "existing user mismatch; no modification"
        raise ReconcileStopError(msg)


def attach_user(mc: Command, names: set[str], access: str, secret: str) -> None:
    """Create the journaled user when absent and attach the bucket policy."""
    if access not in names:
        mc("admin", "user", "add", "store", stdin=(access + "\n" + secret + "\n").encode())
    info = mc("admin", "user", "info", "store", access)[0]
    if not info.get("policyName"):
        mc("admin", "policy", "attach", "store", POLICY_NAME, "--user", access)


def render_secret(c: Credentials) -> dict[str, object]:
    """Render the automation-namespace Secret for n8n binary data.

    Flat accessKey/accessSecret data keys: the chart mounts them with
    secretKeyRef, not as a JSON file.
    """
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "n8n-s3-storage", "namespace": "automation"},
        "type": "Opaque",
        "data": {
            "accessKey": base64.b64encode(c["n8n"]["access"].encode()).decode(),
            "accessSecret": base64.b64encode(c["n8n"]["secret"].encode()).decode(),
        },
    }


def main() -> None:
    """Plan or reconcile the n8n RustFS bucket, policy and user."""
    p = argparse.ArgumentParser()
    p.add_argument("--credentials", type=Path, required=True)
    p.add_argument("--mc", required=True)
    p.add_argument("--mc-sha256", required=True)
    p.add_argument("--apply", action="store_true")
    args = p.parse_args()
    private_directory(args.credentials.parent)
    private(args.credentials)
    if hashlib.sha256(Path(args.mc).read_bytes()).hexdigest() != args.mc_sha256:
        msg = "mc binary digest mismatch"
        raise ValueError(msg)
    c = json.loads(args.credentials.read_text())
    validate_credentials(c)
    if not args.apply:
        print(
            f"Plan: private {BUCKET} bucket; dedicated n8n user; {POLICY_NAME} policy. No changes."
        )
        return
    os.umask(PRIVATE_DIRECTORY_UMASK)
    journal_path = args.credentials.with_name("n8n-objectstore-journal.json")
    intended = {c["n8n"]["access"]: hashlib.sha256(c["n8n"]["secret"].encode()).hexdigest()}
    journal = load_journal(journal_path, intended)
    with tempfile.TemporaryDirectory(prefix="rustfs-private-") as tmp:
        Path(tmp, "config.json").write_text(
            json.dumps(
                {
                    "version": "10",
                    "aliases": {
                        "store": {
                            "url": c["endpoint"],
                            "accessKey": c["root"]["access"],
                            "secretKey": c["root"]["secret"],
                            "api": "S3v4",
                            "path": "on",
                        }
                    },
                }
            )
        )

        def mc(*a: str, stdin: bytes | None = None) -> list[CommandRow]:
            return run(args.mc, tmp, list(a), stdin)

        users = mc("admin", "user", "list", "store")
        names = {r["accessKey"] for r in users}
        policies = mc("admin", "policy", "list", "store")
        policy_names = {r["policy"] for r in policies}
        buckets = mc("ls", "store")
        bucket_names = {r["key"].rstrip("/") for r in buckets}
        verify_existing_policy(mc, Path(tmp), policy_names)
        verify_existing_user(mc, journal, c["n8n"]["access"], exists=c["n8n"]["access"] in names)
        if journal is None:
            fd = os.open(journal_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, PRIVATE_FILE_MODE)
            with os.fdopen(fd, "w") as output:
                json.dump(intended, output)
        if BUCKET not in bucket_names:
            mc("mb", f"store/{BUCKET}")
        require_private_bucket(mc)
        if POLICY_NAME not in policy_names:
            path = Path(tmp) / "n8n-binary.json"
            path.write_text(json.dumps(IDENTITY_POLICY))
            mc("admin", "policy", "create", "store", POLICY_NAME, str(path))
        attach_user(mc, names, c["n8n"]["access"], c["n8n"]["secret"])
        output = args.credentials.with_name("n8n-s3.secret.json")
        if output.exists() or output.is_symlink():
            private(output)
            if json.loads(output.read_text()) != render_secret(c):
                msg = "existing rendered Secret differs; no overwrite"
                raise ReconcileStopError(msg)
        else:
            fd = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, PRIVATE_FILE_MODE)
            with os.fdopen(fd, "w") as out:
                json.dump(render_secret(c), out)
        print(
            "n8n object store reconciled. Run live credential and negative tests before activation."
        )


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        raise SystemExit(STOP_MSG) from None
