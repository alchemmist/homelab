"""Rehearse locked Socrat API admission on a disposable local k3d cluster."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlsplit

import yaml

from ci.quality.charts import ManifestLoader
from ci.quality.common import ROOT, command


class Resource(TypedDict):
    """Fields required to admit a locked resource."""

    apiVersion: str
    kind: str
    metadata: dict[str, str]


class Entry(TypedDict):
    """Resource and default namespace."""

    namespace: str
    object: Resource


class Lock(TypedDict):
    """Recovery inputs from the platform lock."""

    objects: list[Entry]
    secretReferences: list[dict[str, str]]


def local_cluster(config: Path) -> list[str]:
    """Accept only a dedicated recovery kubeconfig with a loopback API and k3d nodes."""
    kubectl = ["kubectl", "--kubeconfig", str(config), "--request-timeout=30s"]
    view = json.loads(command([*kubectl, "config", "view", "--minify", "-o", "json"]).stdout)
    context = view["current-context"]
    endpoint = urlsplit(view["clusters"][0]["cluster"]["server"])
    if not context.startswith("k3d-socrat-recovery-") or endpoint.hostname not in {
        "127.0.0.1",
        "::1",
    }:
        msg = "Use a dedicated local k3d-socrat-recovery-* kubeconfig"
        raise ValueError(msg)
    nodes = json.loads(command([*kubectl, "get", "nodes", "-o", "json"]).stdout)["items"]
    if not nodes or any(not node["metadata"]["name"].startswith(context + "-") for node in nodes):
        msg = "Recovery kubeconfig does not lead to the expected k3d nodes"
        raise ValueError(msg)
    return kubectl


def apply(kubectl: list[str], docs: list[Resource], *, dry_run: bool) -> int:
    """Apply only the supplied files; hide API output that could include object values."""
    if not docs:
        return 0
    args = [*kubectl, "apply", "--server-side", "--field-manager=kosm", "-o", "name", "-f", "-"]
    if dry_run:
        args.append("--dry-run=server")
    result = command(args, stdin=yaml.safe_dump_all(docs), allowed=(0, 1), timeout=120)
    if result.returncode:
        for line in result.stderr.splitlines():
            if line.startswith("error: unable to recognize") and "no matches for kind" in line:
                print(line)
    return result.returncode


def stage(kubectl: list[str], lock: Lock, crd_files: list[Path]) -> None:
    """Stage namespaces, CRDs and fixture-only Secret references, without workloads."""
    objects = [entry["object"] for entry in lock["objects"]]
    crds = {
        doc["metadata"]["name"]: doc for doc in objects if doc["kind"] == "CustomResourceDefinition"
    }
    for path in crd_files:
        for doc in yaml.load_all(path.read_text(), Loader=ManifestLoader):
            if doc and doc.get("kind") == "CustomResourceDefinition":
                crds.setdefault(doc["metadata"]["name"], doc)
    secret_metadata = []
    for secret in lock["secretReferences"]:
        name, namespace = secret.get("name"), secret.get("namespace")
        if not isinstance(name, str) or not name or not isinstance(namespace, str) or not namespace:
            msg = "Recovery Secret references require a name and namespace"
            raise ValueError(msg)
        secret_metadata.append({"name": name, "namespace": namespace})
    namespaces = {entry.get("namespace", "") for entry in lock["objects"]}
    namespaces |= {secret["namespace"] for secret in secret_metadata}
    namespaces |= {doc["metadata"]["name"] for doc in objects if doc["kind"] == "Namespace"}
    if apply(
        kubectl,
        [
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": name}}
            for name in sorted(namespaces - {""})
        ],
        dry_run=False,
    ) or apply(kubectl, list(crds.values()), dry_run=False):
        msg = "Could not stage recovery namespaces or CRDs"
        raise RuntimeError(msg)
    command(
        [
            *kubectl,
            "wait",
            "--for=condition=Established",
            "--timeout=90s",
            *(f"crd/{name}" for name in sorted(crds)),
        ],
        timeout=110,
    )
    fixture_secrets: list[Resource] = [
        {"apiVersion": "v1", "kind": "Secret", "metadata": secret} for secret in secret_metadata
    ]
    if apply(kubectl, fixture_secrets, dry_run=False):
        msg = "Could not stage recovery fixture Secret references"
        raise RuntimeError(msg)


def admit(kubectl: list[str], lock: Lock) -> bool:
    """Report each API/kind batch admitted by the clean server."""
    batches: dict[tuple[str, str], list[Resource]] = {}
    namespaces: dict[str, dict[str, bool]] = {}
    rejected: set[tuple[str, str]] = set()
    for entry in lock["objects"]:
        doc = entry["object"]
        api, kind = doc["apiVersion"], doc["kind"]
        if api not in namespaces:
            endpoint = f"/apis/{api}" if "/" in api else f"/api/{api}"
            discovery = command([*kubectl, "get", "--raw", endpoint], allowed=(0, 1))
            resources = (
                json.loads(discovery.stdout)["resources"] if discovery.returncode == 0 else []
            )
            namespaces[api] = {
                resource["kind"]: resource["namespaced"]
                for resource in resources
                if "/" not in resource["name"]
            }
        scope = namespaces[api].get(kind)
        metadata = doc["metadata"]
        if scope is None or (not scope and metadata.get("namespace")):
            rejected.add((api, kind))
        if scope and entry.get("namespace") and not metadata.get("namespace"):
            doc = {**doc, "metadata": {**metadata, "namespace": entry["namespace"]}}
        batches.setdefault((api, kind), []).append(doc)
    total = 0
    for (api, kind), docs in sorted(batches.items()):
        if (api, kind) in rejected or apply(kubectl, docs, dry_run=True):
            print(f"Admission incomplete: {api} {kind} ({len(docs)} objects)")
        else:
            total += len(docs)
    print(f"Server-side dry run admitted {total}/{len(lock['objects'])} locked objects")
    return total == len(lock["objects"])


def main() -> int:
    """Run using an explicit kubeconfig and reviewed CRD inputs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kubeconfig", type=Path, required=True)
    parser.add_argument("--crds", type=Path, action="append", default=[])
    options = parser.parse_args()
    kubectl = local_cluster(options.kubeconfig)
    lock = json.loads((ROOT / "kosm.lock").read_text())
    stage(kubectl, lock, options.crds)
    return 0 if admit(kubectl, lock) else 1


if __name__ == "__main__":
    raise SystemExit(main())
