#!/usr/bin/env python3
"""Offline local Argo source/value-file and selected current-document pointers.

No rendering, download, live reconciliation or historical-document rewrites.
External chart contents, web routes and Markdown fragments are not verified.
"""

import hashlib
import json
import re
import tomllib
import urllib.parse
from pathlib import Path
from typing import NamedTuple, TypedDict, cast

import yaml

from ci.quality.common import command

ROOT = Path(__file__).resolve().parents[1]


def inside(root: Path, path: Path) -> Path:
    """Return the resolved path only while it stays inside the given root."""
    path = path.resolve()
    if not path.is_relative_to(root.resolve()):
        msg = "Source pointer escapes repository"
        raise ValueError(msg)
    return path


def _gather_refs(name: str, sources: list[dict[str, object]]) -> dict[str, dict[str, object]]:
    """Collect and validate the file-scoped ref names declared by the sources."""
    refs: dict[str, dict[str, object]] = {}
    for source in sources:
        if "ref" in source:
            ref = cast("str", source["ref"])
            if not re.fullmatch(r"[A-Za-z0-9_-]+", ref) or ref in refs:
                raise ValueError("Duplicate/invalid source ref: " + name)
            refs[ref] = source
    return refs


class _ScanContext(NamedTuple):
    """File-scoped state shared by the per-source pointer validators."""

    root: Path
    repo: str
    name: str
    refs: dict[str, dict[str, object]]
    active_values: set[Path]


def _local_chart_targets(context: _ScanContext, source: dict[str, object], path: str) -> int:
    """Validate one local source directory's chart and default values pointers."""
    root, _, name, _, active_values = context
    if Path(path).is_absolute():
        raise ValueError("Argo source path must be repository-relative: " + name)
    target = inside(root, root / path)
    if not target.is_dir():
        raise ValueError("Missing local source directory: " + name)
    chart = inside(root, target / "Chart.yaml")
    defaults = inside(root, target / "values.yaml")
    if chart.is_file() and defaults.is_file():
        active_values.add(defaults)
    if "helm" in source and not chart.is_file():
        raise ValueError("Missing Helm Chart.yaml: " + name)
    return 1


def _commissioned_source(context: _ScanContext, source: dict[str, object]) -> bool:
    """Verify exact historical chart inputs without relying on checkout history."""
    if context.name != "x-ui.yaml" or source.get("path") != "charts/x-ui":
        return False
    pins = json.loads((ROOT / "ci/x-ui-commissioning-pins.json").read_text())
    files = pins.get(source.get("targetRevision"))
    if not files:
        return False
    helm = {"releaseName": "x-ui", "parameters": []}
    if "charts/x-ui/values-first-writer.yaml" in files:
        helm["valueFiles"] = ["values-first-writer.yaml"]
    if source.get("helm") != helm or set(source) != {
        "repoURL",
        "targetRevision",
        "helm",
        "path",
    }:
        return False
    return all(
        hashlib.sha256(inside(context.root, context.root / path).read_bytes()).hexdigest() == digest
        for path, digest in files.items()
    )


def _local_source_targets(context: _ScanContext, source: dict[str, object], path: object) -> int:
    """Validate a local source's chart directory or required ref form."""
    local = source["repoURL"] == context.repo
    if local:
        if source.get("targetRevision") != "main" and not _commissioned_source(context, source):
            raise ValueError(
                "Cannot verify non-main local source against current checkout: " + context.name
            )
        if path:
            return _local_chart_targets(context, source, cast("str", path))
        if not source.get("ref"):
            raise ValueError("Local source requires path or ref: " + context.name)
    return 0


def _ref_value_target(context: _ScanContext, value: str) -> Path:
    """Resolve a $ref-scoped value file to its registered and local path."""
    root, repo, name, refs, _ = context
    match = re.fullmatch(r"\$([^/]+)/(.+)", value)
    if not match or match[1] not in refs:
        raise ValueError("Undefined value-file ref: " + name)
    if Path(match[2]).is_absolute():
        raise ValueError("Ref values must be repository-relative: " + name)
    ref = refs[match[1]]
    if ref["repoURL"] != repo or ref.get("targetRevision") != "main":
        raise ValueError("Cannot verify nonlocal/non-main value-file ref: " + name)
    return inside(root, root / match[2])


def _value_targets(
    context: _ScanContext,
    source: dict[str, object],
    *,
    local: bool,
    path: object,
) -> int:
    """Validate every Helm value file of one source against repository relative paths.

    Deliberately strict even with ignoreMissingValueFiles.
    Optional values need a separately reviewed contract, not
    silently skipping the file.
    """
    pointers = 0
    if "helm" not in source:
        value_files: list[object] = []
    else:
        helm = source["helm"]
        if not isinstance(helm, dict):
            raise TypeError("Expected a source helm section mapping: " + context.name)
        value_files = helm.get("valueFiles", [])
    for value in value_files:
        target = _resolve_value_target(context, value, local=local, path=path)
        if not target.is_file():
            raise ValueError("Missing local values file: " + context.name)
        pointers += 1
        context.active_values.add(target)
    return pointers


def _resolve_value_target(
    context: _ScanContext, value: object, *, local: bool, path: object
) -> Path:
    """Resolve one value-file entry to a local path using its declared scope."""
    if isinstance(value, str) and value.startswith("$"):
        return _ref_value_target(context, value)
    if local and path:
        text = cast("str", value)
        if Path(text).is_absolute():
            raise ValueError("Helm values must be repository-relative: " + context.name)
        return inside(context.root, context.root / cast("str", path) / text)
    raise ValueError("Cannot verify external relative values offline: " + context.name)


def applications(
    root: Path, directory: str, repo: str
) -> tuple[int, int, dict[tuple[str, str], set[Path]]]:
    """Scan every Application document into per-owner pointers and value files."""
    base = inside(root, root / directory)
    if not base.is_dir():
        msg = "Missing Application directory"
        raise ValueError(msg)
    files = sorted(base.rglob("*.yaml"))
    if not files:
        msg = "Empty Application inventory"
        raise ValueError(msg)
    _check_stack_application_paths(root, files)
    names: set[tuple[str, str]] = set()
    values_by_owner: dict[tuple[str, str], set[Path]] = {}
    pointers = 0
    for file in files:
        app = yaml.safe_load(inside(root, file).read_text())
        if app.get("kind") != "Application":
            raise ValueError("Expected Application: " + file.name)
        identity = (app["metadata"].get("namespace", "argocd"), app["metadata"]["name"])
        if identity in names:
            raise ValueError("Duplicate Application identity: " + file.name)
        names.add(identity)
        active_values = values_by_owner.setdefault(identity, set())
        spec = app["spec"]
        if ("source" in spec) == ("sources" in spec):
            raise ValueError("Require exactly one source/sources form: " + file.name)
        sources = spec.get("sources", [spec.get("source")])
        if not sources:
            raise ValueError("Empty Application sources: " + file.name)
        refs = _gather_refs(file.name, sources)
        context = _ScanContext(root, repo, file.name, refs, active_values)
        for source in sources:
            path = source.get("path")
            pointers += _local_source_targets(context, source, path)
            pointers += _value_targets(context, source, local=source["repoURL"] == repo, path=path)
    _check_stack_owner_names(root, names)
    return len(names), pointers, values_by_owner


def _check_stack_owner_names(root: Path, applications: set[tuple[str, str]]) -> None:
    """Reject legacy Socrat owners in the delegated Argo Application catalog."""
    stack = root / "kosm.toml"
    if not stack.is_file():
        return

    direct = {"root", "kosm"}
    direct.update(
        name
        for name, config in tomllib.loads(stack.read_text()).items()
        if isinstance(config, dict) and config.get("enabled") is not False
    )
    overlap = sorted(
        name for namespace, name in applications if namespace == "argocd" and name in direct
    )
    if overlap:
        msg = "Delegated Applications overlap with direct Kosm or retired owners: "
        raise ValueError(msg + ", ".join(overlap))


def _check_stack_application_paths(root: Path, files: list[Path]) -> None:
    """Require the Application catalog to match the explicit Kosm declarations."""
    stack = root / "kosm.toml"
    if not stack.is_file():
        return

    argo = tomllib.loads(stack.read_text()).get("argo-cd", {})
    pattern = argo.get("apps")
    declared: set[str] = set()
    if isinstance(pattern, str):
        declared = {
            file.relative_to(root).as_posix()
            for file in root.glob(pattern)
            if file.is_file() and file.suffix in {".yaml", ".yml"}
        }

    expected = {file.relative_to(root).as_posix() for file in files}
    if expected != declared:
        difference = ", ".join(sorted(expected.symmetric_difference(declared)))
        raise ValueError("Kosm Application catalog differs from Git: " + difference)


def _stack_values(root: Path, active_values: dict[tuple[str, str], set[Path]]) -> None:
    """Register values consumed directly by Kosm Helm components."""
    stack = root / "kosm.toml"
    if not stack.is_file():
        return

    for name, table in tomllib.loads(stack.read_text()).items():
        if not isinstance(table, dict) or table.get("enabled") is False:
            continue
        chart, namespace, values = (table.get(key) for key in ("chart", "namespace", "values"))
        if name == "argo-cd" and isinstance(table.get("access"), dict):
            active_values.setdefault(("argocd", name), set()).add(stack)
        if isinstance(chart, str) and isinstance(namespace, str) and isinstance(values, str):
            active_values.setdefault((namespace, name), set()).add(inside(root, root / values))


class _CurrentValuesBinding(TypedDict):
    source: str
    application: str
    path: list[str]
    documents: list[str]


def _document_links(root: Path, name: str) -> None:
    """Verify every relative link in a registered document resolves locally."""
    file = inside(root, root / name)
    text = file.read_text()
    for link in re.findall(r"\]\(([^\s)]+)", text):
        url = urllib.parse.urlsplit(link)
        if url.scheme or url.netloc or not url.path or url.path.startswith("/"):
            continue
        target = inside(root, file.parent / urllib.parse.unquote(url.path))
        if not target.exists():
            raise ValueError("Broken local document link: " + name)


def _current_values(
    root: Path,
    binding: _CurrentValuesBinding,
    active_values: dict[tuple[str, str], set[Path]],
) -> None:
    """Verify a documented current value is live and quoted in its documents."""
    source = inside(root, root / binding["source"])
    owner = ("argocd", binding["application"])
    if source not in active_values.get(owner, set()):
        msg = "Documented values are not consumed by their registered Application"
        raise ValueError(msg)
    value = (
        tomllib.loads(source.read_text())
        if source.suffix == ".toml"
        else yaml.safe_load(source.read_text())
    )
    for key in binding["path"]:
        value = value[key]
    if not isinstance(value, str) or not value:
        msg = "Expected nonempty current-value pointer"
        raise ValueError(msg)
    for name in binding["documents"]:
        if "`" + value + "`" not in inside(root, root / name).read_text():
            raise ValueError("Current documentation value drift: " + name)


def check(root: Path = ROOT) -> tuple[int, int]:
    """Check the requested inputs."""
    c = json.loads((root / "deploy/contracts/source-pointers.json").read_text())
    if c["schemaVersion"] != 1:
        msg = "Unsupported source pointer schema"
        raise ValueError(msg)
    root_application = yaml.safe_load(inside(root, root / c["rootApplication"]).read_text())
    source = root_application["spec"]["source"]
    if (
        source["repoURL"] != c["repoURL"]
        or source["path"] != c["applicationDirectory"]
        or source["targetRevision"] != "main"
    ):
        msg = "Root Application no longer owns the checked source directory"
        raise ValueError(msg)
    count, pointers, active_values = applications(root, c["applicationDirectory"], c["repoURL"])
    _stack_values(root, active_values)
    for name in c["documents"]:
        _document_links(root, name)
    for binding in c["currentValues"]:
        _current_values(root, binding, active_values)
    return count, pointers


def check_platform_lock(root: Path) -> None:
    """Verify the checked-in stack lock against its declared repository inputs."""
    lock = json.loads((root / "kosm.lock").read_text())
    inputs = lock.get("inputs")
    required = {"kosm.toml", "deploy/argocd/apps", "deploy/kosm-active"}
    if (
        lock.get("schemaVersion") != 1
        or not isinstance(inputs, list)
        or not required.issubset(inputs)
    ):
        msg = "Invalid Socrat platform lock"
        raise ValueError(msg)
    for path in inputs:
        inside(root, root / path)
        if path in {".", "kosm.lock"} or path.startswith(("/", ":")):
            msg = "Invalid platform lock input path"
            raise ValueError(msg)

    raw = command(
        [
            "git",
            "--literal-pathspecs",
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
            "--",
            *inputs,
        ],
        cwd=root,
    ).stdout.encode()
    fingerprint = hashlib.sha256()
    for name in sorted(raw.split(b"\0")):
        if not name or Path(name.decode()).name == "kosm.lock":
            continue
        path = root / name.decode()
        if not path.exists() and not path.is_symlink():
            continue
        if path.is_symlink() or not path.is_file():
            msg = "Platform lock input must be a regular file"
            raise ValueError(msg)
        data = inside(root, path).read_bytes()
        fingerprint.update(
            str(len(name)).encode() + b":" + name + b":" + str(len(data)).encode() + b":"
        )
        fingerprint.update(data)
    if fingerprint.hexdigest() != lock.get("inputSha256"):
        msg = "Stale kosm.lock. Run kosm render --runtime-overlay deploy/kosm-active."
        raise ValueError(msg)


if __name__ == "__main__":
    count, pointers = check()
    check_platform_lock(ROOT)
    print(
        f"Source pointers OK: {count} Applications, "
        f"{pointers} local source/value pointers and registered current docs"
    )
