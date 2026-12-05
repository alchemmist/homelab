"""Ensure Thanos object-store credential secrets exist in Kubernetes."""

import base64
import json
import secrets
import subprocess
import sys
from typing import cast


def kubectl(
    binary: str,
    kubeconfig: str,
    namespace: str,
    args: "list[str]",
    payload: "str | None" = None,
) -> str:
    """Execute the kubectl operation."""
    command = [binary, "kubectl", "--kubeconfig", kubeconfig, "-n", namespace, *args]
    result = subprocess.run(command, input=payload, text=True, capture_output=True, check=False)
    if result.returncode != 0:
        sys.stderr.write(result.stderr)
        raise SystemExit(result.returncode)
    return result.stdout


def exists(binary: str, kubeconfig: str, namespace: str, name: str) -> bool:
    """Execute the exists operation."""
    result = subprocess.run(
        [binary, "kubectl", "--kubeconfig", kubeconfig, "-n", namespace, "get", "secret", name],
        text=True,
        capture_output=True,
        check=False,
    )
    return result.returncode == 0


def read_secret(binary: str, kubeconfig: str, namespace: str, name: str) -> dict[str, str]:
    """Execute the read_secret operation."""
    raw = kubectl(binary, kubeconfig, namespace, ["get", "secret", name, "-o", "json"])
    data = cast("dict[str, str]", json.loads(raw)["data"])
    return {key: base64.b64decode(value).decode() for key, value in data.items()}


def apply_secret(
    binary: str, kubeconfig: str, namespace: str, name: str, data: dict[str, str]
) -> None:
    """Execute the apply_secret operation."""
    body = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": name, "namespace": namespace},
        "type": "Opaque",
        "stringData": data,
    }
    kubectl(binary, kubeconfig, namespace, ["apply", "-f", "-"], json.dumps(body))


def filesystem_config(directory: str) -> str:
    """Execute the filesystem_config operation."""
    return "type: FILESYSTEM\nconfig:\n  directory: " + directory + "\n"


def ensure(binary: str, kubeconfig: str, namespace: str) -> "list[str]":
    """Execute the ensure operation."""
    created: list[str] = []
    if not exists(binary, kubeconfig, namespace, "thanos-objstore-raw"):
        apply_secret(
            binary,
            kubeconfig,
            namespace,
            "thanos-objstore-raw",
            {
                "objstore.yml": filesystem_config("/var/lib/socrat-thanos"),
            },
        )
        created.append("thanos-objstore-raw")
    if not exists(binary, kubeconfig, namespace, "thanos-shelf-token"):
        apply_secret(
            binary,
            kubeconfig,
            namespace,
            "thanos-shelf-token",
            {
                "token": secrets.token_urlsafe(32),
            },
        )
        created.append("thanos-shelf-token")
    print("created" if created else "present")
    return created


def main() -> int:
    """Execute the main operation."""
    binary, kubeconfig, namespace = sys.argv[1:4]
    ensure(binary, kubeconfig, namespace)
    return 0


if __name__ == "__main__":
    sys.exit(main())
