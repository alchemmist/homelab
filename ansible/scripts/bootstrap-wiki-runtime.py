"""Bootstrap the wiki runtime resources on the Kubernetes cluster."""

import argparse
import base64
import json
import secrets
import shlex
import subprocess
from typing import cast

MIN_BOOTSTRAP_TOKEN_CHARS = 32


class BootstrapError(Exception):
    """Exception raised when the wiki runtime bootstrap fails."""


class Kubernetes:
    """Kubernetes client that shells out to kubectl."""

    def __init__(self, command: list[str]) -> None:
        """Initialize the Kubernetes client."""
        self.command = command

    def run(self, *args: str, payload: object | None = None) -> str:
        """Run a kubectl subcommand and return trimmed stdout."""
        result = subprocess.run(
            self.command + list(args),
            input=json.dumps(payload) if payload else None,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode:
            message = (
                "kubectl failed; inspect resource permissions and availability "
                "without logging secret payloads"
            )
            raise BootstrapError(message)
        return result.stdout

    def get(self, kind: str, name: str, namespace: str) -> dict[str, object] | None:
        """Fetch one object if present, or None when not found."""
        value = self.run("-n", namespace, "get", kind, name, "--ignore-not-found", "-o", "json")
        if not value.strip():
            return None
        resource_map: dict[str, object] = json.loads(value)
        return resource_map

    def create(self, resource: dict[str, object]) -> None:
        """Create a resource from the given manifest on stdin."""
        self.run("create", "-f", "-", payload=resource)


def encoded(value: str) -> str:
    """Base64-encode one credential for Secret data fields."""
    return base64.b64encode(value.encode()).decode()


def decoded(value: str) -> str:
    """Decode one strict base64 Secret value or fail without leaking it."""
    try:
        return base64.b64decode(value, validate=True).decode()
    except (ValueError, UnicodeError, TypeError):
        message = "Invalid encoded credential in source Secret"
        raise BootstrapError(message) from None


def resource(kind: str, name: str, namespace: str, **fields: object) -> dict[str, object]:
    """Build one namespaced Kubernetes manifest with extra fields."""
    return {
        "apiVersion": "v1",
        "kind": kind,
        "metadata": {"name": name, "namespace": namespace},
        **fields,
    }


def required_data(item: dict[str, object] | None, key: str) -> str:
    """Read one required string field from a Secret's data mapping."""
    data = (item or {}).get("data", {})
    value = data.get(key) if isinstance(data, dict) else None
    if not isinstance(value, str) or not value:
        message = "Required credential/configuration field is missing"
        raise BootstrapError(message)
    return value


def prerequisites(_kube: Kubernetes) -> list[dict[str, object]]:
    """List the namespace manifest required before runtime Secrets exist."""
    return [{"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "wiki"}}]


def _data_pvc() -> dict[str, object]:
    """Build the helm-kept data PVC bound to the local-path storage class."""
    return {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": {
            "name": "wiki-runtime-data",
            "namespace": "wiki",
            "annotations": {"helm.sh/resource-policy": "keep"},
        },
        "spec": {
            "accessModes": ["ReadWriteOnce"],
            "storageClassName": "local-path",
            "resources": {"requests": {"storage": "5Gi"}},
        },
    }


def _check_pvc(existing_pvc: dict[str, object] | None) -> None:
    """Reject an existing data PVC that no longer matches the storage policy."""
    if not existing_pvc:
        return
    spec = existing_pvc.get("spec")
    if isinstance(spec, dict):
        storage, modes = spec.get("storageClassName"), spec.get("accessModes")
    else:
        storage, modes = None, None
    if storage != "local-path" or modes != ["ReadWriteOnce"]:
        message = "Existing wiki-runtime-data PVC has unexpected storage configuration"
        raise BootstrapError(message)


def _check_secrets(existing: list[dict[str, object] | None]) -> None:
    """Refuse to touch existing bootstrap/git Secrets whose payloads look damaged."""
    token = decoded(required_data(existing[1], "token")) if existing[1] else ""
    if existing[1] and len(token) < MIN_BOOTSTRAP_TOKEN_CHARS:
        message = "Existing bootstrap Secret token is unexpectedly short; not overwriting it"
        raise BootstrapError(message)
    if existing[2]:
        for key in ("id_ed25519", "known_hosts"):
            required_data(existing[2], key)


def _git_secret(
    kube: Kubernetes, existing_git: dict[str, object] | None, *, skip_legacy_git: bool
) -> dict[str, object] | None:
    """Materialize the runtime git Secret from reviewed wiki-editor sources."""
    if existing_git or skip_legacy_git:
        return None
    key = required_data(kube.get("secret", "wiki-editor-git", "wiki"), "id_ed25519")
    decoded(key)
    hosts = required_data(kube.get("configmap", "wiki-editor-hosts", "wiki"), "known_hosts")
    return resource(
        "Secret",
        "wiki-runtime-git",
        "wiki",
        type="Opaque",
        data={"id_ed25519": key, "known_hosts": encoded(hosts)},
    )


def bootstrap(kube: Kubernetes, *, skip_legacy_git: bool = False) -> list[str]:
    """Create missing wiki runtime storage and Secrets; never rotate existing ones."""
    infrastructure = prerequisites(kube)
    targets = [
        ("persistentvolumeclaim", "wiki-runtime-data", "wiki"),
        ("secret", "wiki-runtime-bootstrap", "wiki"),
        ("secret", "wiki-runtime-git", "wiki"),
    ]
    existing: list[dict[str, object] | None] = [kube.get(*target) for target in targets]
    pvc = _data_pvc()
    _check_pvc(existing[0])
    _check_secrets(existing)
    bootstrap_secret = (
        resource(
            "Secret",
            "wiki-runtime-bootstrap",
            "wiki",
            type="Opaque",
            data={"token": encoded(secrets.token_urlsafe(48))},
        )
        if not existing[1]
        else None
    )
    git_secret = _git_secret(kube, existing[2], skip_legacy_git=skip_legacy_git)
    results: list[str] = []
    for item in infrastructure:
        metadata = cast("dict[str, object]", item["metadata"])
        kind = str(item["kind"]).lower()
        namespace = str(metadata.get("namespace", "wiki"))
        old = kube.get(kind, str(metadata["name"]), namespace)
        if not old:
            kube.create(item)
            results.append(
                str(metadata.get("namespace", "cluster"))
                + "/"
                + str(metadata["name"])
                + ": created"
            )
    staged: list[dict[str, object] | None] = [pvc, bootstrap_secret, git_secret]
    for target, old, staged_manifest in zip(targets, existing, staged, strict=False):
        if not old and staged_manifest is not None:
            kube.create(staged_manifest)
        results.append(
            f"{target[2]}/{target[1]}: "
            + ("preserved" if old else "created" if staged_manifest is not None else "skipped")
        )
    return results


def main() -> None:
    """Create the wiki runtime prerequisites, reporting what was idempotently created."""
    parser = argparse.ArgumentParser(
        description=(
            "Create isolated wiki runtime storage and Secret prerequisites "
            "without changing routes or deployments"
        )
    )
    parser.add_argument(
        "--kubectl",
        default="k3s kubectl",
        help="Executable and arguments, for example kubectl --kubeconfig /path/config",
    )
    parser.add_argument("--skip-legacy-git", action="store_true")
    args = parser.parse_args()

    def require_command(argv: "list[str]") -> "list[str]":
        """Fail with the reviewed error when the kubectl command is empty."""
        if not argv:
            message = "kubectl command must not be empty"
            raise BootstrapError(message)
        return argv

    try:
        command = require_command(shlex.split(args.kubectl))
        for line in bootstrap(Kubernetes(command), skip_legacy_git=args.skip_legacy_git):
            print(line)
    except (BootstrapError, OSError, json.JSONDecodeError):
        parser.exit(
            1,
            "Wiki runtime bootstrap failed; no secret values were printed. "
            "Check required source resources and existing target configuration.\n",
        )


if __name__ == "__main__":
    main()
