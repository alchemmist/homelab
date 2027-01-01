"""Compare rendered Socrat resource identities across reconciliation owners."""

from __future__ import annotations

import json
import os
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, cast

import yaml

from ci.quality import charts
from ci.quality.common import ROOT, command, raw_command_input

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

REPOSITORY = "https://github.com/alchemmist/homelab.git"
CLUSTER_KINDS = {
    "APIService",
    "ClusterIssuer",
    "ClusterRole",
    "ClusterRoleBinding",
    "CustomResourceDefinition",
    "GatewayClass",
    "IngressClass",
    "MutatingWebhookConfiguration",
    "Namespace",
    "Node",
    "PersistentVolume",
    "PriorityClass",
    "RuntimeClass",
    "StorageClass",
    "ValidatingAdmissionPolicy",
    "ValidatingAdmissionPolicyBinding",
    "ValidatingWebhookConfiguration",
    "VolumeAttachment",
    "CSIDriver",
    "CSINode",
    "ClusterQueue",
    "ResourceFlavor",
    "AdmissionCheck",
    "WorkloadPriorityClass",
    "ClusterTriggerAuthentication",
}


class Source(TypedDict, total=False):
    """Supported Argo source settings."""

    repoURL: str
    targetRevision: str
    chart: str
    path: str
    ref: str
    helm: dict[str, object]
    directory: dict[str, bool]


class HelmOptions(TypedDict, total=False):
    """Chart overrides consumed by the renderer."""

    valueFiles: list[str]
    releaseName: str
    valuesObject: dict[str, object]
    parameters: list[dict[str, object]]


def documents(text: str) -> list[dict[str, object]]:
    """Read Kubernetes documents, including a flat Kubernetes List."""
    result = []
    for doc in yaml.load_all(text, Loader=charts.ManifestLoader):
        if doc is None:
            continue
        if isinstance(doc, dict) and doc.get("kind") == "List":
            items = doc.get("items")
            if not isinstance(items, list):
                msg = "Kubernetes List has no items array"
                raise ValueError(msg)
            result.extend(items)
        else:
            result.append(doc)
    for doc in result:
        if (
            not isinstance(doc, dict)
            or not isinstance(doc.get("apiVersion"), str)
            or not isinstance(doc.get("kind"), str)
            or not isinstance(doc.get("metadata"), dict)
        ):
            msg = "Rendered manifest is missing Kubernetes resource identity"
            raise TypeError(msg)
    return result


class LockEntry(TypedDict):
    """One locked Kubernetes resource."""

    identity: str
    object: dict[str, object]


def lock_catalog(lock: dict[str, object]) -> dict[str, dict[str, object]]:
    """Read the exact Application objects the selected plan applies."""
    return {
        entry["identity"]: entry["object"]
        for entry in cast("list[LockEntry]", lock["objects"])
        if entry["identity"] in cast("dict[str, str]", lock["argoApplications"])
    }


def identity(doc: Mapping[str, object], namespace: str, cluster_kinds: set[str]) -> str | None:
    """Identify a Kubernetes object independently of its served API version."""
    kind = doc["kind"]
    metadata = cast("dict[str, str]", doc["metadata"])
    name = metadata.get("name")
    if not name and metadata.get("generateName"):
        return None
    if not name:
        msg = f"{kind} has no resource name"
        raise ValueError(msg)
    group = str(doc["apiVersion"]).rpartition("/")[0] or "core"
    scope = "" if kind in cluster_kinds else metadata.get("namespace", namespace)
    return f"{group}/{kind}/{scope}/{name}"


def overlaps(owners: Sequence[tuple[str, str, Sequence[Mapping[str, object]]]]) -> list[str]:
    """Report each identity rendered by more than one owner."""
    cluster_kinds = CLUSTER_KINDS | {
        cast("dict[str, dict[str, str]]", doc["spec"])["names"]["kind"]
        for _, _, docs in owners
        for doc in docs
        if doc.get("kind") == "CustomResourceDefinition"
        and cast("dict[str, object]", doc["spec"])["scope"] == "Cluster"
    }
    claims: dict[str, set[str]] = {}
    for owner, namespace, docs in owners:
        for doc in docs:
            key = identity(doc, namespace, cluster_kinds)
            if key:
                claims.setdefault(key, set()).add(owner)
    return [
        f"{key}: {', '.join(sorted(claimants))}"
        for key, claimants in sorted(claims.items())
        if len(claimants) > 1
    ]


def inside(root: Path, relative: str) -> Path:
    """Resolve a declared source without escaping its checked-out revision."""
    path = (root / relative).resolve(strict=True)
    if not path.is_relative_to(root):
        msg = "Source escapes the checked-out revision"
        raise ValueError(msg)
    return path


def checkout(revision: str, tmp: Path) -> Path:
    """Read a pinned commit from the local Git object database."""
    if revision == "main":
        return ROOT
    resolved = command(["git", "rev-parse", "--verify", revision + "^{commit}"], cwd=ROOT)
    commit = resolved.stdout.strip()
    if revision != commit:
        msg = "Application source is not an immutable Git commit"
        raise ValueError(msg)
    dest = tmp / commit
    if not dest.exists():
        archive = tmp / (commit + ".tar")
        result = raw_command_input(["git", "archive", "--format=tar", commit], stdin_bytes=b"")
        result.check_returncode()
        archive.write_bytes(result.stdout)
        dest.mkdir()
        with tarfile.open(archive) as source:
            source.extractall(dest, filter="data")
    return dest


def helm_docs(
    source: Source,
    refs: dict[str, Source],
    location: tuple[Path, Path | None],
    owner: tuple[str, str],
    tmp: Path,
) -> list[dict[str, object]]:
    """Render the declared chart version and apply its Argo Helm overrides."""
    root, path = location
    name, namespace = owner
    helm = cast("HelmOptions", source.get("helm", {}))
    if set(helm) - {"releaseName", "valuesObject", "valueFiles", "parameters"}:
        msg = "Unsupported Helm options"
        raise ValueError(msg)
    values = []
    for value in helm.get("valueFiles", []):
        if value.startswith("$"):
            ref, relative = value[1:].split("/", 1)
            ref_source = refs[ref]
            if ref_source["repoURL"] != REPOSITORY:
                msg = "Unsupported external values repository"
                raise ValueError(msg)
            values.append(inside(checkout(ref_source["targetRevision"], tmp), relative))
        elif path is not None:
            values.append(inside(root, (path / value).relative_to(root).as_posix()))
        else:
            msg = "External chart values must use a pinned local values reference"
            raise ValueError(msg)
    release = helm.get("releaseName", name)
    args = ["helm", "template", release, str(path) if path else source["chart"], "--include-crds"]
    if path is None:
        repo = source["repoURL"]
        args += ["--version", source["targetRevision"]]
        if repo.startswith("https://"):
            args += ["--repo", repo]
        elif repo.startswith("ghcr.io/"):
            args[3] = f"oci://{repo}/{source['chart']}"
        else:
            msg = "Unsupported external chart repository"
            raise ValueError(msg)
    inline = helm.get("valuesObject", {})
    args += charts.arguments(
        {
            "release": release,
            "namespace": namespace,
            "values": values,
            "inline_values": inline,
            "parameters": helm.get("parameters", []),
        }
    )
    for version in charts.API_VERSIONS:
        args += ["--api-versions", version]
    result = command(args, stdin=json.dumps(inline), timeout=45)
    return documents(result.stdout)


def render_source(
    source: Source,
    refs: dict[str, Source],
    name: str,
    namespace: str,
    tmp: Path,
) -> list[dict[str, object]]:
    """Render a declared Helm, Kustomize, or directory Application source."""
    if "chart" in source:
        return helm_docs(source, refs, (ROOT, None), (name, namespace), tmp)
    if "path" not in source and "ref" in source:
        return []
    if source["repoURL"] != REPOSITORY or set(source) - {
        "repoURL",
        "targetRevision",
        "path",
        "helm",
        "directory",
        "ref",
    }:
        msg = "Unsupported Application source"
        raise ValueError(msg)
    root = checkout(source["targetRevision"], tmp)
    path = inside(root, source["path"])
    if (path / "Chart.yaml").is_file():
        return helm_docs(source, refs, (root, path), (name, namespace), tmp)
    if any(
        (path / filename).is_file()
        for filename in ("kustomization.yaml", "kustomization.yml", "Kustomization")
    ):
        return documents(command(["kubectl", "kustomize", str(path)], cwd=root, timeout=45).stdout)
    directory: dict[str, bool] = source.get("directory", {})
    if set(directory) - {"recurse"}:
        msg = "Unsupported directory options"
        raise ValueError(msg)
    pattern = "**/*" if directory.get("recurse") else "*"
    return [
        doc
        for file in sorted(path.glob(pattern))
        if file.is_file() and file.suffix in {".yaml", ".yml", ".json"}
        for doc in documents(inside(root, file.relative_to(root).as_posix()).read_text())
    ]


class AppSpec(TypedDict):
    """Application rendering inputs."""

    destination: dict[str, str]
    sources: list[Source]
    source: Source


def legacy_catalog(base: str) -> set[str] | None:
    """Collect Application identities from a pre-lock revision."""
    previous: set[str] = set()
    legacy = command(["git", "show", f"{base}:deploy/argocd/root.yaml"], cwd=ROOT, allowed=(0, 128))
    if legacy.returncode:
        print("Base Application catalog unavailable: no lock or legacy root Application")
        return None
    (root_app,) = documents(legacy.stdout)
    source = cast("AppSpec", root_app["spec"])["source"]
    if source.get("path") != "deploy/argocd/apps" or source.get("directory") != {"recurse": True}:
        print("Base Application catalog unavailable: unsupported legacy root source")
        return None
    paths = command(["git", "ls-tree", "-r", "--name-only", base, "--", source["path"]], cwd=ROOT)
    for path in paths.stdout.splitlines():
        if Path(path).suffix not in {".yaml", ".yml"}:
            continue
        for doc in documents(command(["git", "show", f"{base}:{path}"], cwd=ROOT).stdout):
            if doc.get("kind") == "Application":
                key = identity(doc, "argocd", CLUSTER_KINDS)
                if key is not None:
                    previous.add(key)
    return previous


def catalog_diff(current: set[str]) -> None:
    """List added and removed Application identities against the PR base."""
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    if not event_path:
        return
    pr = json.loads(Path(event_path).read_text()).get("pull_request")
    if not pr:
        return
    base = pr["base"]["sha"]
    previous = set()
    raw = command(["git", "show", f"{base}:kosm.lock"], cwd=ROOT, allowed=(0, 128))
    if raw.returncode == 0:
        previous = set(json.loads(raw.stdout)["argoApplications"])
    else:
        catalog = legacy_catalog(base)
        if catalog is None:
            return
        previous = catalog
    for label, keys in (("Added", current - previous), ("Removed", previous - current)):
        print(f"{label} Applications: {', '.join(sorted(keys)) or '(none)'}")


def check() -> bool:
    """Print coverage and fail on reconciler collisions."""
    lock = json.loads((ROOT / "kosm.lock").read_text())
    catalog = lock_catalog(lock)
    if set(catalog) != set(lock["argoApplications"]):
        msg = "Lock catalog is missing Application objects"
        raise ValueError(msg)
    catalog_diff(set(catalog))
    owners = [("Kosm", row.get("namespace", ""), [row["object"]]) for row in lock["objects"]]
    incomplete = []
    with tempfile.TemporaryDirectory(prefix="socrat-argo-ownership-") as directory:
        for key, app in sorted(catalog.items()):
            spec = cast("AppSpec", app["spec"])
            namespace = spec["destination"].get("namespace", "default")
            sources = spec.get("sources", [spec.get("source", {})])
            refs = {source["ref"]: source for source in sources if "ref" in source}
            for index, source in enumerate(sources):
                try:
                    rendered = render_source(
                        source,
                        refs,
                        cast("dict[str, str]", app["metadata"])["name"],
                        namespace,
                        Path(directory),
                    )
                    for doc in rendered:
                        identity(doc, namespace, CLUSTER_KINDS)
                except (
                    KeyError,
                    OSError,
                    TypeError,
                    ValueError,
                    RuntimeError,
                    subprocess.SubprocessError,
                    yaml.YAMLError,
                ) as exc:
                    incomplete.append(f"{key} source {index + 1} ({type(exc).__name__})")
                else:
                    owners.append((key, namespace, rendered))
    rendered_count = len(owners) - len(lock["objects"])
    print(f"Application catalog: {len(catalog)}; rendered sources: {rendered_count}")
    for missing in incomplete:
        print(f"Ownership coverage incomplete: {missing}")
    conflicts = overlaps(owners)
    for conflict in conflicts:
        print(f"Resource ownership conflict: {conflict}")
    return not incomplete and not conflicts


if __name__ == "__main__":
    raise SystemExit(0 if check() else 1)
