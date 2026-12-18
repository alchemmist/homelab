#!/usr/bin/env python3
"""Explicit offline-configured bootstrap; never run by chart or Argo.

Requires a reviewed mc binary and private credentials JSON. No secrets on argv,
stdout, inherited environment, or child output. Dedicated NEW users, not root
service accounts. Existing users/policies must match or reconciliation stops.
"""

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Protocol, TypedDict


class AccessSecret(TypedDict):
    """One machine identity's access key and secret."""

    access: str
    secret: str


class Credentials(TypedDict):
    """Parsed machine credentials JSON with root and dedicated roles."""

    endpoint: str
    root: AccessSecret
    reader: AccessSecret
    writer: AccessSecret


class CommandRow(TypedDict, total=False):
    """Fields consumed from the different mc JSON response records."""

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


def policy(actions: Iterable[str]) -> dict[str, object]:
    """Execute policy."""
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": ["s3:" + a for a in actions],
                "Resource": ["arn:aws:s3:::spi-evidence/spi/v1/*"],
            }
        ],
    }


POLICIES = {
    "spi-reader": policy(["GetObject"]),
    "spi-writer": policy(["GetObject", "PutObject"]),
    "spi-console-reader": policy(["GetObject"]),
}


class PolicyFormatError(ValueError):
    """A policy document carries fields or shapes outside the pinned contract."""


EXPECTED_ROLE_COUNT = 3
MAX_RESPONSE_BYTES = 1024 * 1024
STOP_MSG = "Bootstrap stopped safely; inspect private state; no secrets or response bodies printed."


def canonical_policy(document: object) -> dict[str, object]:
    """Execute canonical_policy."""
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
        row = {"Effect": statement.get("Effect")}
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
    """Execute private_directory."""
    s = path.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
        msg = "private owned directory required"
        raise ValueError(msg)


def private(path: Path) -> None:
    """Execute private."""
    s = path.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
        msg = "private owned regular credentials file required"
        raise ValueError(msg)


def run(mc: str, config: str, args: Sequence[str], stdin: bytes | None = None) -> list[CommandRow]:
    """Execute run."""
    result = subprocess.run(
        [mc, "--config-dir", config, "--json", *args],
        input=stdin,
        capture_output=True,
        check=False,
        timeout=60,
        env={"PATH": os.defpath, "HOME": config, "LANG": "C"},
    )
    if result.returncode or len(result.stdout) > MAX_RESPONSE_BYTES:
        msg = "bootstrap request failed; stop and inspect privately; no automatic retry"
        raise ValueError(msg)
    rows: list[CommandRow] = []
    decoder = json.JSONDecoder()
    text = result.stdout.decode().strip()
    while text:
        row, n = decoder.raw_decode(text)
        rows.append(row)
        text = text[n:].lstrip()
    if any(row.get("status") == "error" for row in rows):
        msg = "bootstrap request failed"
        raise ValueError(msg)
    return rows


def validate_credentials(c: Credentials) -> None:
    """Fail unless the parsed credentials match the private port-forward contract.

    An operator port-forward is required, never a public root/admin
    endpoint.
    """
    if c["endpoint"] != "http://127.0.0.1:19000":
        msg = "private port-forward required"
        raise ValueError(msg)
    for role in ("root", "reader", "writer"):
        for key in ("access", "secret"):
            if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", c[role][key]):
                msg = "invalid credential"
                raise ValueError(msg)
    if any(
        len({c[x][field] for x in ("root", "reader", "writer")}) != EXPECTED_ROLE_COUNT
        for field in ("access", "secret")
    ):
        msg = "separate identities and secrets required"
        raise ValueError(msg)


def load_ownership_journal(path: Path, intended: dict[str, str]) -> object:
    """Load the required ownership journal unless absent."""
    if not path.exists():
        return None
    private(path)
    journal = json.loads(path.read_text())
    if journal != intended:
        msg = "machine credentials differ from ownership journal"
        raise ValueError(msg)
    return journal


def create_missing_policies(
    mc: Command, tmp: Path, policy_names: set[str], names: tuple[str, ...]
) -> None:
    """Create any absent prefix policy from the pinned documents."""
    for name in names:
        if name not in policy_names:
            path = tmp / (name + ".json")
            path.write_text(json.dumps(POLICIES[name]))
            mc("admin", "policy", "create", "store", name, str(path))


def read_policy(path: Path, name: str) -> dict[str, object]:
    """Accept raw policy JSON or the exact named RustFS 1.0.4 mc envelope."""
    doc = json.loads(path.read_text())
    if isinstance(doc, dict) and set(doc) == {
        "policy_name",
        "policy",
        "create_date",
        "update_date",
    }:
        if doc["policy_name"] != name:
            msg = "unexpected policy name"
            raise PolicyFormatError(msg)
        doc = doc["policy"]
    return canonical_policy(doc)


def verify_existing_policies(mc: Command, tmp: Path, policy_names: set[str]) -> None:
    """Require every existing pinned policy to match its pinned document."""
    for name, document in POLICIES.items():
        if name in policy_names:
            path = tmp / (name + ".existing.json")
            mc("admin", "policy", "info", "store", name, "--policy-file", str(path))
            if read_policy(path, name) != canonical_policy(document):
                msg = "existing policy mismatch; no overwrite"
                raise ValueError(msg)


def verify_existing_users(
    mc: Command, names: set[str], journal: object, accesses: dict[str, str]
) -> None:
    """Require existing journaled users to match the pinned user contract."""
    for role, access in accesses.items():
        if access in names:
            if journal is None:
                msg = "existing user without ownership journal; no adoption"
                raise ValueError(msg)
            info = mc("admin", "user", "info", "store", access)[0]
            if (
                info.get("policyName", "") not in ("", "spi-" + role)
                or info.get("memberOf")
                or info.get("userStatus") != "enabled"
            ):
                msg = "existing user mismatch; no modification"
                raise ValueError(msg)


def require_private_bucket(mc: Command) -> None:
    """Verify the evidence bucket is absent of any anonymous access.

    No anonymous policy is created; the bucket is verified private
    before any credentials are granted.
    """
    anonymous = mc("anonymous", "get", "store/spi-evidence")
    if not anonymous or anonymous[0].get("permission") != "private":
        msg = "private bucket verification failed; stop"
        raise ValueError(msg)


def attach_spi_users(
    mc: Command, names: set[str], accesses: dict[str, str], secrets: dict[str, str]
) -> None:
    """Create the journaled users when absent and attach their prefix policy.

    Only the journaled users are attached, so creation is safe to
    resume after an interruption.
    """
    for role in ("reader", "writer"):
        if accesses[role] not in names:
            mc(
                "admin",
                "user",
                "add",
                "store",
                stdin=(accesses[role] + "\n" + secrets[role] + "\n").encode(),
            )
        info = mc("admin", "user", "info", "store", accesses[role])[0]
        if not info.get("policyName"):
            mc(
                "admin",
                "policy",
                "attach",
                "store",
                "spi-" + role,
                "--user",
                accesses[role],
            )


def main() -> None:
    """Execute main.

    Inventories must succeed before any mutation; a failure is never
    interpreted as absence.
    """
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
        plan_message = (
            "Plan: private spi-evidence bucket; dedicated reader/writer users; "
            "three prefix policies. No changes."
        )
        print(plan_message)
        return
    os.umask(0o077)
    journal_path = args.credentials.with_name("bootstrap-journal.json")
    intended = {
        c[role]["access"]: hashlib.sha256(c[role]["secret"].encode()).hexdigest()
        for role in ("reader", "writer")
    }
    journal = load_ownership_journal(journal_path, intended)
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
        verify_existing_policies(mc, Path(tmp), policy_names)
        verify_existing_users(
            mc,
            names,
            journal,
            {role: c[role]["access"] for role in ("reader", "writer")},
        )
        if journal is None:
            fd = os.open(journal_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w") as output:
                json.dump(intended, output)
        if "spi-evidence" not in bucket_names:
            mc("mb", "store/spi-evidence")
        require_private_bucket(mc)
        create_missing_policies(mc, Path(tmp), policy_names, tuple(POLICIES))
        attach_spi_users(
            mc,
            names,
            {role: c[role]["access"] for role in ("reader", "writer")},
            {role: c[role]["secret"] for role in ("reader", "writer")},
        )
        print("Bootstrap reconciled. Run live credential and negative IAM tests before activation.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError):
        raise SystemExit(STOP_MSG) from None
