#!/usr/bin/env python3
"""Optional Authentik public keys -> reviewed Ansible assignments. GET/plan only by default.

Never executes Ansible or writes to Authentik/hosts. Export contains public keys only.
Bindings are an append-only Git ledger, NOT username/email/group matching.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import ssl
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import IO, TYPE_CHECKING, Never, cast, override
from urllib.request import HTTPRedirectHandler, Request

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from email.message import Message

ROOT = Path(__file__).resolve().parents[1]
BINDINGS = ROOT / "deploy/identity/ssh-bindings.json"
POLICY = ROOT / "deploy/identity/ssh-assignments.json"
EXCLUDED = {"root", "alchemmist", "ghactions"}
MAX_KEYS = 32
MAX_KEY_BYTES = 16384
CONTROL_LIMIT = 32
DELIMITER = 127
MIN_TOKEN = 33
MAX_TOKEN = 126
MIN_KEY_PARTS = 2
KEY_TYPES = (
    "ssh-ed25519",
    "ssh-rsa",
    "ecdsa-sha2-nistp256",
    "sk-ssh-ed25519@openssh.com",
    "sk-ecdsa-sha2-nistp256@openssh.com",
)


class RefusedError(ValueError):
    """Safe error, deliberately excludes raw API responses/attributes/credentials.

    The Refused alias is public and retained for existing
    callers/tests that assert on the old spelling.
    """


Refused = RefusedError


def require(ok: object, message: str) -> None:
    """Raise an error when a required condition is not met."""
    if not ok:
        raise RefusedError(message)


def fields(obj: object, expected: Sequence[str]) -> None:
    """Perform the fields operation."""
    require(
        isinstance(obj, dict) and set(obj) == set(expected),
        "Unexpected document fields",
    )


def canonical_uuid(value: object) -> str:
    """Perform the canonical uuid operation."""
    try:
        text = value if isinstance(value, str) else ""
        require(text != "", "Canonical UUID required")
        require(str(uuid.UUID(text)) == text, "Canonical UUID required")
    except (ValueError, AttributeError):
        msg = "Canonical UUID required"
        raise RefusedError(msg) from None
    require(uuid.UUID(text).int != 0, "Nonzero UUID required")
    return text


def read_json(path: Path) -> object:
    """Perform the read json operation.

    Decoder errors are deliberately excluded from the raise path: they
    can contain supplied private material.
    """

    def unique_pairs(pairs: Iterable[tuple[str, object]]) -> dict[str, object]:
        result = {}
        for key, value in pairs:
            require(key not in result, "Duplicate JSON field")
            result[key] = value
        return result

    try:
        return json.loads(Path(path).read_text(), object_pairs_hook=unique_pairs)
    except (OSError, ValueError):
        msg = "Cannot read valid JSON input"
        raise RefusedError(msg) from None


def bindings_map(document: object) -> dict[str, str]:
    """Perform the bindings map operation."""
    fields(document, ["version", "bindings"])
    doc = cast("dict[str, object]", document)
    require(
        doc["version"] == 1 and isinstance(doc["bindings"], list),
        "Invalid binding ledger",
    )
    result: dict[str, str] = {}
    for entry in cast("list[object]", doc["bindings"]):
        fields(entry, ["uuid", "name"])
        ent = cast("dict[str, object]", entry)
        ident = canonical_uuid(ent["uuid"])
        name = ent["name"]
        if not isinstance(name, str):
            msg = "Restricted Linux username required"
            raise RefusedError(msg)
        require(
            re.fullmatch(r"[a-z_][a-z0-9_-]{0,30}", name) and name not in EXCLUDED,
            "Restricted Linux username required",
        )
        require(
            ident not in result and name not in result.values(),
            "Duplicate UUID or Linux username",
        )
        result[ident] = name
    return result


def validate_history(current: Mapping[str, str], histories: Sequence[object]) -> None:
    """Perform the validate history operation."""
    for old in histories:
        for ident, name in bindings_map(old).items():
            require(
                current.get(ident) == name,
                "Immutable binding removed or changed; retain tombstones",
            )


def binding_history() -> list[object]:
    """Fail closed without full Git history. A binding is never reused, even after revoke."""

    def git(*args: str) -> str:
        try:
            return subprocess.run(
                ["git", "-C", str(ROOT), *args],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            msg = "Full Git checkout required for binding history"
            raise RefusedError(msg) from None

    require(
        git("rev-parse", "--is-shallow-repository") == "false",
        "Shallow binding history refused",
    )
    path = str(BINDINGS.relative_to(ROOT))
    revisions = git("log", "--full-history", "--format=%H", "HEAD", "--", path).splitlines()
    result: list[object] = []
    for revision in revisions:
        try:
            result.append(json.loads(git("show", revision + ":" + path)))
        except ValueError:
            msg = "Invalid committed binding history"
            raise RefusedError(msg) from None
    return result


def host_list(value: object) -> list[str]:
    """Perform the host list operation."""
    require(
        isinstance(value, list)
        and all(isinstance(h, str) and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,62}", h) for h in value),
        "Explicit inventory hosts required",
    )
    items = cast("list[str]", value)
    require(len(set(items)) == len(items), "Duplicate host assignment")
    return items


def _rows(value: object) -> list[dict[str, object]]:
    """Narrow a validated JSON list of objects for strict typing."""
    return cast("list[dict[str, object]]", value)


def validate_policy(policy: object, bindings: Mapping[str, str]) -> dict[str, object]:
    """Perform the validate policy operation."""
    fields(policy, ["version", "public_key_attribute", "assignments"])
    doc = cast("dict[str, object]", policy)
    require(doc["version"] == 1, "Unsupported policy version")
    attr = doc["public_key_attribute"]
    require(
        isinstance(attr, str) and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,63}", attr),
        "Invalid attribute name",
    )
    require(isinstance(doc["assignments"], list), "Assignment list required")
    seen: set[str] = set()
    for row in cast("list[object]", doc["assignments"]):
        fields(row, ["uuid", "state", "hosts", "revoked_hosts"])
        r = cast("dict[str, object]", row)
        ident = canonical_uuid(r["uuid"])
        require(
            ident in bindings and ident not in seen,
            "Unbound or duplicate assignment UUID",
        )
        seen.add(ident)
        require(
            r["state"] in ["present", "disabled"],
            "Explicit present/disabled state required",
        )
        hosts, revoked = host_list(r["hosts"]), host_list(r["revoked_hosts"])
        require(bool(hosts or revoked), "Empty host scope refused")
        require(not set(hosts) & set(revoked), "Active and revoked hosts overlap")
        require(
            r["state"] != "present" or bool(hosts),
            "Present assignment needs explicit hosts",
        )
    return doc


def validate_transition(policy: Mapping[str, object], histories: Sequence[object]) -> None:
    """Previously managed hosts must remain explicit, including disabled tombstones."""
    current = {
        r["uuid"] if isinstance(r["uuid"], str) else "": set(
            _key_lines(r["hosts"]) + _key_lines(r["revoked_hosts"])
        )
        for r in _rows(policy["assignments"])
    }
    for old in histories:
        require(
            isinstance(old, dict) and isinstance(old.get("assignments"), list),
            "Invalid policy history",
        )
        old_doc = cast("dict[str, object]", old)
        for row in _rows(old_doc["assignments"]):
            require(
                set(
                    _key_lines(row.get("hosts"), "Invalid policy history")
                    + _key_lines(row.get("revoked_hosts"), "Invalid policy history")
                )
                <= current.get(row["uuid"] if isinstance(row["uuid"], str) else "", set()),
                "Removed host/assignment needs an explicit retained revocation tombstone",
            )


def policy_history() -> list[object]:
    """Perform the policy history operation.

    Same full-checkout trust boundary as bindings: only this fixed
    path is read.
    """
    path = str(POLICY.relative_to(ROOT))
    try:
        revisions = subprocess.run(
            [
                "git",
                "-C",
                str(ROOT),
                "log",
                "--full-history",
                "--format=%H",
                "HEAD",
                "--",
                path,
            ],
            check=True,
            text=True,
            capture_output=True,
        ).stdout.splitlines()
        return [
            json.loads(
                subprocess.run(
                    ["git", "-C", str(ROOT), "show", r + ":" + path],
                    check=True,
                    text=True,
                    capture_output=True,
                ).stdout
            )
            for r in revisions
        ]
    except (OSError, ValueError, subprocess.SubprocessError):
        msg = "Cannot verify assignment history"
        raise RefusedError(msg) from None


def public_keys(value: object) -> tuple[list[str], list[str]]:
    """Perform the public keys operation.

    Untrusted comments are dropped; no authorized_keys options,
    certificates or multiline input survive validation.
    """
    require(
        isinstance(value, list) and 0 < len(value) <= MAX_KEYS,
        "Active assignment needs a public key list",
    )
    result: list[str] = []
    fingerprints: list[str] = []
    for line in cast("list[object]", value):
        require(
            isinstance(line, str)
            and len(line) <= MAX_KEY_BYTES
            and not any(ord(c) < CONTROL_LIMIT or ord(c) == DELIMITER for c in line),
            "Invalid public key line",
        )
        if not isinstance(line, str):
            msg = "Invalid public key line"
            raise RefusedError(msg)
        parts = line.split()
        require(
            len(parts) >= MIN_KEY_PARTS
            and parts[0] in KEY_TYPES
            and re.fullmatch(r"[A-Za-z0-9+/]+={0,3}", parts[1]),
            "Unsupported public key format",
        )
        key = parts[0] + " " + parts[1]
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="ascii") as f:
                f.write(key + "\n")
                f.flush()
                parsed = subprocess.run(
                    ["ssh-keygen", "-l", "-E", "sha256", "-f", f.name],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
        except (OSError, subprocess.SubprocessError):
            msg = "OpenSSH public key parser unavailable"
            raise RefusedError(msg) from None
        match = re.fullmatch(r"\d+ (SHA256:[A-Za-z0-9+/]+) .+\n?", parsed.stdout)
        require(parsed.returncode == 0 and match is not None, "OpenSSH rejected public key")
        if match is None:
            msg = "OpenSSH rejected public key"
            raise RefusedError(msg)
        fingerprint = match.group(1)
        require(fingerprint not in fingerprints, "Duplicate public key")
        fingerprints.append(fingerprint)
        result.append(key)
    return result, fingerprints


class NoRedirect(HTTPRedirectHandler):
    """Redirect handler that refuses to follow HTTP redirects."""

    @override
    def redirect_request(
        self,
        _req: Request,
        _fp: IO[bytes],
        _code: int,
        _msg: str,
        _headers: Message,
        _newurl: str,
    ) -> Never:
        """Refuse Authentik redirects instead of following them."""
        msg = "Authentik redirect refused"
        raise RefusedError(msg)


class Authentik:
    """Authentik HTTP API client used for SSH identity planning."""

    def __init__(self, url: str, token: str | None, ca_file: str | None = None) -> None:
        """Initialize the Authentik client."""
        parsed = urllib.parse.urlsplit(url)
        require(
            parsed.scheme == "https"
            and parsed.hostname
            and not parsed.username
            and not parsed.password
            and parsed.path in ["", "/"]
            and not parsed.query
            and not parsed.fragment,
            "HTTPS Authentik origin required",
        )
        require(
            isinstance(token, str)
            and token
            and token.isascii()
            and all(MIN_TOKEN <= ord(c) <= MAX_TOKEN for c in token),
            "AUTHENTIK_SSH_TOKEN required",
        )
        self.url = url.rstrip("/")
        self.token: str = token if isinstance(token, str) else ""
        self.opener = urllib.request.build_opener(
            NoRedirect(),
            urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=ca_file)),
        )

    def user(self, ident: str) -> dict[str, object]:
        """Fetch the unique user record for a canonical UUID."""
        canonical_uuid(ident)
        query = urllib.parse.urlencode({"uuid": ident, "page_size": 100})
        request = urllib.request.Request(
            self.url + "/api/v3/core/users/?" + query,
            headers={
                "Authorization": "Bearer " + self.token,
                "Accept": "application/json",
            },
            method="GET",
        )
        try:
            with self.opener.open(request, timeout=30) as response:
                raw = response.read(1024 * 1024 + 1)
            require(len(raw) <= 1024 * 1024, "Authentik response too large")
            document = json.loads(raw)
        except (OSError, ValueError, urllib.error.URLError):
            msg = "Authentik read failed (check TLS, token, permissions, API schema)"
            raise RefusedError(msg) from None
        require(
            isinstance(document, dict) and isinstance(document.get("results"), list),
            "Invalid user API response",
        )
        pagination = document.get("pagination")
        require(
            isinstance(pagination, dict) and "next" in pagination and pagination["next"] is None,
            "Incomplete UUID lookup refused",
        )
        rows = document["results"]
        require(
            len(rows) == 1 and isinstance(rows[0], dict) and rows[0].get("uuid") == ident,
            "UUID lookup missing, ambiguous or unsupported",
        )
        first = rows[0]
        return first if isinstance(first, dict) else {}


def digest(value: object) -> str:
    """Perform the digest operation."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def build_plan(
    bindings: Mapping[str, str],
    policy: Mapping[str, object],
    get_user: Callable[[str], Mapping[str, object] | None],
) -> tuple[dict[str, object], list[dict[str, object]]]:
    """Build the plan.

    A UUID lookup must be unique and complete; untrusted next URLs are
    never followed.
    """
    validate_policy(policy, bindings)
    by_host: dict[str, list[dict[str, object]]] = {}
    summary: list[dict[str, object]] = []
    for row in _rows(policy["assignments"]):
        ident = row["uuid"] if isinstance(row["uuid"], str) else ""
        state = row["state"] if isinstance(row["state"], str) else ""
        attr_val = policy["public_key_attribute"]
        attr_key = attr_val if isinstance(attr_val, str) else ""
        keys: list[str] = []
        fingerprints: list[str] = []
        if state == "present":
            user = get_user(ident)
            if user is None:
                msg = "Missing immutable user UUID"
                raise RefusedError(msg)
            require(
                user.get("uuid") == ident,
                "Missing immutable user UUID",
            )
            require(
                user.get("is_active") is True,
                "IdP user inactive; review explicit disabled assignment",
            )
            require(
                user.get("type") == "internal",
                "Only internal human users may be assigned",
            )
            attributes = user.get("attributes")
            require(isinstance(attributes, dict), "Missing user attributes")
            attrs = cast("dict[str, object]", attributes)
            keys, fingerprints = public_keys(attrs.get(attr_key))
        managed_hosts = _key_lines(row["hosts"]) + _key_lines(row["revoked_hosts"])
        for host in managed_hosts:
            effective = "disabled" if host in _key_lines(row["revoked_hosts"]) else state
            by_host.setdefault(host, []).append(
                {
                    "name": bindings[ident],
                    "authentik_uuid": ident,
                    "state": effective,
                    "hosts": [host],
                    "shell": "/bin/bash",
                    "sudo": False,
                    "groups": [],
                    "authorized_keys": keys if effective == "present" else [],
                    "key_fingerprints": fingerprints if effective == "present" else [],
                }
            )
        summary.append(
            {
                "uuid": ident,
                "name": bindings[ident],
                "state": state,
                "hosts": row["hosts"],
                "revoked_hosts": row["revoked_hosts"],
                "fingerprints": fingerprints,
            }
        )
    payload = {
        "version": 1,
        "bindings_digest": digest(bindings),
        "policy_digest": digest(policy),
        "required_hosts": sorted(by_host),
        "by_host": by_host,
    }
    return payload, summary


def export(path: Path, payload: Mapping[str, object], approval: str | None) -> None:
    """Write the export output."""
    require(bool(payload["required_hosts"]), "Empty integration cannot be exported")
    review = digest(payload)
    require(
        approval == review,
        "Export requires --approve-plan with the current review SHA256",
    )
    target = Path(path).resolve()
    require(not target.is_relative_to(ROOT), "Export outside the repository for review")
    document = {
        "homelab_authentik_ssh_payload": payload,
        "homelab_authentik_ssh_review_sha256": review,
    }
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(document, f, indent=2)
            f.write("\n")
    except OSError:
        msg = "Export refused; use a new private output file"
        raise RefusedError(msg) from None


def _key_lines(value: object, message: str = "Explicit inventory hosts required") -> list[str]:
    """Narrow a validated host list for strict typing."""
    require(
        isinstance(value, list) and all(isinstance(h, str) for h in value),
        message,
    )
    return cast("list[str]", value)


def _snapshot_get_user(rows: list[object]) -> Callable[[str], Mapping[str, object] | None]:
    """Return an offline user lookup for a public-only snapshot list."""

    def get_user(ident: str) -> Mapping[str, object] | None:
        matches = [u for u in rows if isinstance(u, dict) and u.get("uuid") == ident]
        require(len(matches) == 1, "Snapshot UUID missing or duplicated")
        return cast("Mapping[str, object]", matches[0])

    return get_user


def _disabled_user(_ident: str) -> Mapping[str, object] | None:
    """Disabled assignments deliberately need no IdP availability."""
    return None


def main(argv: list[str] | None = None) -> int | None:
    """Run the command-line entry point.

    Even low-level exceptions must not echo API bodies, tokens, paths
    or raw keys.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--authentik-url",
        help="HTTPS origin, no API path; token from AUTHENTIK_SSH_TOKEN",
    )
    parser.add_argument(
        "--ca-file", help="Optional trusted CA bundle; verification is always enabled"
    )
    parser.add_argument(
        "--snapshot", type=Path, help="Public-only API user list for OFFLINE PLAN ONLY"
    )
    parser.add_argument(
        "--export",
        type=Path,
        help="Explicit public-only Ansible extra-vars export; no host writes",
    )
    parser.add_argument("--approve-plan", help="SHA256 printed by the reviewed plan")
    args = parser.parse_args(argv)
    try:
        bindings = bindings_map(read_json(BINDINGS))
        validate_history(bindings, binding_history())
        policy = validate_policy(read_json(POLICY), bindings)
        validate_transition(policy, policy_history())
        require(not (args.snapshot and args.export), "Offline snapshot is plan-only")
        get_user: Callable[[str], Mapping[str, object] | None] = _disabled_user
        if args.snapshot:
            users = read_json(args.snapshot)
            require(isinstance(users, list), "Snapshot must be a public-only API user list")
            get_user = _snapshot_get_user(cast("list[object]", users))
        elif any(
            cast("dict[str, object]", r)["state"] == "present"
            for r in cast("list[object]", policy["assignments"])
        ):
            api = Authentik(
                args.authentik_url or "",
                os.environ.get("AUTHENTIK_SSH_TOKEN"),
                args.ca_file,
            )
            get_user = api.user

        payload, summary = build_plan(bindings, policy, get_user)
        print(
            json.dumps(
                {
                    "mode": "read-only-plan",
                    "assignments": summary,
                    "review_sha256": digest(payload),
                    "required_hosts": payload["required_hosts"],
                },
                indent=2,
            )
        )
        if args.export:
            export(args.export, payload, args.approve_plan)
            print("Public-only export created. No Authentik, SSH or Ansible writes performed.")
    except (RefusedError, OSError, ValueError) as error:
        print(
            "REFUSED: "
            + (
                str(error)
                if isinstance(error, RefusedError)
                else "Cannot read trusted input or TLS configuration"
            ),
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
