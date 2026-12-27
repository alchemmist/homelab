"""Prepare high-availability failover credentials for the LMS deployment."""

from __future__ import annotations

import json
import secrets
import subprocess


def kube(*args: str, document: dict[str, object] | None = None) -> dict[str, object]:
    """Run one kubectl verb and return its parsed JSON object."""
    r = subprocess.run(
        ["kubectl", *args],
        input=json.dumps(document) if document else None,
        text=True,
        capture_output=True,
        check=False,
    )
    if r.returncode:
        msg = "Kubernetes operation failed; sensitive output suppressed"
        raise RuntimeError(msg)
    return json.loads(r.stdout) if r.stdout.strip() else {}


existing = subprocess.run(
    ["kubectl", "-n", "lms", "get", "secret", "lms-ha-app", "-o", "name"],
    capture_output=True,
    check=False,
)
if existing.returncode:
    obj: dict[str, object] = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "lms-ha-app", "namespace": "lms"},
        "type": "kubernetes.io/basic-auth",
        "stringData": {"username": "lms", "password": secrets.token_urlsafe(36)},
    }
    kube("create", "-f", "-", "-o", "json", document=obj)
print(json.dumps({"applicationCredentialPrepared": True, "secretsPrinted": False}))
existing = subprocess.run(
    ["kubectl", "-n", "lms", "get", "secret", "lms-backup-key", "-o", "name"],
    capture_output=True,
    check=False,
)
if existing.returncode:
    obj = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "lms-backup-key", "namespace": "lms"},
        "type": "Opaque",
        "stringData": {"passphrase": secrets.token_urlsafe(48)},
    }
    kube("create", "-f", "-", "-o", "json", document=obj)
print(json.dumps({"backupEncryptionCredentialPrepared": True, "secretsPrinted": False}))
