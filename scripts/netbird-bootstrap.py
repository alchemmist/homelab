#!/usr/bin/env python3
"""Claim a NetBird v0.82.0 instance only through a loopback port-forward.

The public forwarder denies /api/setup. This client refuses the public FQDN,
never sends create_pat, and never prints the password or a personal access token.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Callable

ROOT = Path(__file__).resolve().parents[1]
EMAIL_MIN_CHARS = 3
EMAIL_MAX_CHARS = 254
PASSWORD_MIN_CHARS = 8
NAME_MAX_CHARS = 128


def require(ok: object, message: str) -> None:
    """Fail with the given message unless the constraint holds."""
    if not ok:
        raise ValueError(message)


def setup_body(email: object, password: object, name: object) -> "dict[str, str]":
    """Validate and assemble the SetupRequest body without any PAT creation fields.

    Only SetupRequest required fields are sent: create_pat is
    omitted, so no setup PAT is ever requested.
    """
    require(
        isinstance(email, str)
        and EMAIL_MIN_CHARS <= len(email) <= EMAIL_MAX_CHARS
        and email.count("@") == 1,
        "email invalid",
    )
    require(isinstance(password, str) and len(password) >= PASSWORD_MIN_CHARS, "password too short")
    require(
        isinstance(name, str) and bool(name.strip()) and len(name) <= NAME_MAX_CHARS,
        "name required",
    )
    email_text = cast("str", email)
    password_text = cast("str", password)
    name_text = cast("str", name)
    return {"email": email_text, "password": password_text, "name": name_text.strip()}


def assert_loopback(origin: object) -> None:
    """Require a plain http loopback origin with no credentials or API path."""
    require(isinstance(origin, str) and "://" in origin, "origin required")
    origin_text = cast("str", origin)
    scheme, rest = origin_text.split("://", 1)
    require(scheme == "http", "bootstrap requires a local http port-forward")
    require("@" not in rest, "credentials in the URL are forbidden")
    hostport = rest.split("/", 1)[0]
    host = hostport
    if host.startswith("["):
        require(host.endswith("]") or "]:" in host, "invalid IPv6 origin")
        host = host[1:].split("]", 1)[0]
    elif ":" in hostport:
        host = hostport.rsplit(":", 1)[0]
    require(host in {"127.0.0.1", "localhost", "::1"}, "bootstrap target must be loopback")
    require(rest.endswith((hostport, hostport + "/")), "do not pass an API path")

    lowered = origin_text.lower()
    require(
        "netbird." not in lowered and "alchemmist" not in lowered,
        "public FQDN is not a bootstrap target",
    )


def redact(payload: object) -> "dict[str, object]":
    """Keep only non-secret fields from the setup response, flagging any issued PAT."""
    require(
        isinstance(payload, dict) and "user_id" in payload and "email" in payload,
        "unexpected setup response",
    )
    payload_map = cast("dict[str, object]", payload)
    redacted = {"user_id": payload_map["user_id"], "email": payload_map["email"]}
    if payload_map.get("personal_access_token"):
        redacted["personal_access_token_redacted"] = True
    return redacted


def claim(
    origin: str,
    email: object,
    password: object,
    name: object,
    opener: "Callable[[str, object], object]",
) -> "dict[str, object]":
    """Run the loopback-only setup claim and return the redacted response."""
    assert_loopback(origin)
    base = origin.rstrip("/")
    status = opener(base + "/api/instance", None)
    require(
        isinstance(status, dict) and status.get("setup_required") is True,
        "instance is not waiting for setup",
    )
    body = setup_body(email, password, name)
    require(
        "create_pat" not in body and "password" in body,
        "setup body drifted from SetupRequest",
    )
    result = opener(base + "/api/setup", body)
    return redact(result)


def env_credentials() -> tuple[str, str, str]:
    """Read the bootstrap credentials from the expected environment variables."""
    return (
        os.environ.get("NB_BOOTSTRAP_EMAIL", ""),
        os.environ.get("NB_BOOTSTRAP_PASSWORD", ""),
        os.environ.get("NB_BOOTSTRAP_NAME", ""),
    )


def urllib_opener(url: str, body: object) -> object:
    """Perform the HTTP GET or POST against the local endpoint and decode JSON."""
    data = None if body is None else json.dumps(body).encode()
    method = "GET" if body is None else "POST"
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        msg = "setup endpoint rejected the request"
        raise ValueError(msg) from exc


def main() -> None:
    """Claim the instance via the loopback origin and print only redacted output."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--origin",
        required=True,
        help="Loopback origin from kubectl port-forward, not the public FQDN",
    )
    a = p.parse_args()
    email, password, name = env_credentials()
    result = claim(a.origin, email, password, name, urllib_opener)
    print(json.dumps(result, indent=2))
    for secret in (password, os.environ.get("NB_BOOTSTRAP_PASSWORD", "")):
        require(
            not secret or secret not in json.dumps(result),
            "bootstrap output included a credential",
        )


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(
            "BLOCKED: " + (str(exc) if isinstance(exc, ValueError) else type(exc).__name__),
            file=sys.stderr,
        )
        sys.exit(2)
