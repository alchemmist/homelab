#!/usr/bin/env python3
"""Provision only a new dedicated OpenHands Redis credential; never rotate/adopt.

Default GET-only. --apply creates the missing Secret via stdin, never argv/Git.
Does not read or modify Authentik, existing OIDC credentials or Canvas secrets.
"""

import argparse
import base64
import json
import secrets
import subprocess

SESSION_HEX = "0123456789abcdef"
PASSWORD_LEN = 64

NAME = "openhands-oidc-sessions"
LABELS = {"app": NAME, "app.kubernetes.io/managed-by": "homelab-openhands"}


def main() -> None:
    """Print or create the dedicated session Secret, refusing any ownership drift."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    raw = subprocess.check_output(
        [
            "kubectl",
            "-n",
            "identity",
            "get",
            "secret",
            NAME,
            "--ignore-not-found",
            "-o",
            "json",
        ]
    )
    if raw:
        obj = json.loads(raw)
        if not all(obj["metadata"].get("labels", {}).get(k) == v for k, v in LABELS.items()):
            msg = "Secret ownership drift; stop"
            raise RuntimeError(msg)
        data = obj["data"]
        password = base64.b64decode(data["password"]).decode()
        config = base64.b64decode(data["redis.conf"]).decode()
        if len(password) != PASSWORD_LEN:
            msg = "Unexpected credential; stop"
            raise RuntimeError(msg)
        if any(c not in SESSION_HEX for c in password):
            msg = "Unexpected credential; stop"
            raise RuntimeError(msg)
        if config != redis_config(password):
            msg = "Redis config drift; stop"
            raise RuntimeError(msg)
        print("Dedicated session Secret already provisioned; unchanged")
        return
    if not a.apply:
        print("Would create only identity/" + NAME + "; no existing credential changes")
        return
    password = secrets.token_hex(32)
    obj = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": NAME, "namespace": "identity", "labels": LABELS},
        "type": "Opaque",
        "stringData": {"password": password, "redis.conf": redis_config(password)},
    }
    subprocess.run(["kubectl", "create", "-f", "-"], input=json.dumps(obj), text=True, check=True)


def redis_config(password: str) -> str:
    """Render the reviewed redis.conf text for the dedicated session credential."""
    return (
        "bind 0.0.0.0\nport 6379\nprotected-mode yes\nrequirepass "
        + password
        + '\nsave ""'
        + "\nappendonly no"
        + "\nmaxmemory 64mb"
        + "\nmaxmemory-policy noeviction"
        + "\ndir /data"
        + "\nloglevel warning"
        + "\n"
    )


if __name__ == "__main__":
    main()
