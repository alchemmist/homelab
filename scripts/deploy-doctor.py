#!/usr/bin/env python3
"""Read-only first-release checks. Never print Secret objects or their values."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

import yaml

if TYPE_CHECKING:
    from collections.abc import Iterator

ROOT = Path(__file__).resolve().parents[1]


def _mapping(value: object) -> "dict[str, object]":
    """Return the mapping view of a rendered YAML value."""
    return cast("dict[str, object]", value)


def _sequence(value: object) -> "list[object]":
    """Return the sequence view of a rendered YAML value."""
    return cast("list[object]", value)


def _text(value: object) -> str:
    """Return the string view of a rendered YAML value."""
    return cast("str", value)


def containers(node: object) -> "Iterator[dict[str, object]]":
    """Yield every nested pod-style node that declares a containers key."""
    if isinstance(node, dict):
        if "containers" in node:
            yield node
        for value in node.values():
            yield from containers(value)
    elif isinstance(node, list):
        for value in node:
            yield from containers(value)


def _image_pull_refs(pod: dict[str, object], refs: "set[tuple[str, str, str]]") -> None:
    """Collect required image pull secrets of one pod node."""
    for pull in _sequence(pod.get("imagePullSecrets", [])):
        refs.add(("secret", _text(_mapping(pull)["name"]), ".dockerconfigjson"))


def _volume_refs(vol: object, refs: "set[tuple[str, str, str]]") -> None:
    """Collect required config map and secret volume references of one volume."""
    volume = _mapping(vol)
    for field, kind, name_attr in [
        ("configMap", "configmap", "name"),
        ("secret", "secret", "secretName"),
    ]:
        if field not in volume:
            continue
        target = _mapping(volume[field])
        if target.get("optional"):
            continue
        name = _text(target[name_attr])
        refs.add((kind, name, ""))
        for item in _sequence(target.get("items", [])):
            refs.add((kind, name, _text(_mapping(item)["key"])))


def _container_refs(container: object, refs: "set[tuple[str, str, str]]") -> None:
    """Collect required secret and config map key references of one container."""
    node = _mapping(container)
    for env in _sequence(node.get("env", [])):
        source = _mapping(_mapping(env).get("valueFrom", {}))
        for field, kind in [
            ("secretKeyRef", "secret"),
            ("configMapKeyRef", "configmap"),
        ]:
            ref = source.get(field)
            if not ref or _mapping(ref).get("optional"):
                continue
            mapping = _mapping(ref)
            refs.add((kind, _text(mapping["name"]), _text(mapping["key"])))


def _pod_refs(pod: dict[str, object], refs: "set[tuple[str, str, str]]") -> None:
    """Collect every required object reference declared by one pod node."""
    _image_pull_refs(pod, refs)
    for vol in _sequence(pod.get("volumes", [])):
        _volume_refs(vol, refs)
    for container in _sequence(pod["containers"]) + _sequence(pod.get("initContainers", [])):
        _container_refs(container, refs)


def requirements(docs: "list[object]") -> "list[tuple[str, str, str]]":
    """Collect every required object reference across the rendered documents."""
    refs: set[tuple[str, str, str]] = set()
    for doc in docs:
        for pod in containers(doc):
            _pod_refs(pod, refs)
    return sorted(refs)


def main() -> int:
    """Check one application's declared namespace and required objects.

    Only a boolean marker reaches stdout, never contents —
    including on errors.
    """
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("app")
    p.add_argument("--context", help="also check live objects in this explicit kubectl context")
    a = p.parse_args()
    if not re.fullmatch("[a-z][a-z0-9-]{0,40}", a.app):
        p.error("invalid application name")
    chart = ROOT / "charts" / a.app
    values = ROOT / "deploy" / a.app / "values.yaml"
    manifest = yaml.safe_load((ROOT / "deploy/argocd/apps" / (a.app + ".yaml")).read_text())["spec"]
    ns = manifest["destination"]["namespace"]
    if manifest["source"].get("path") != "charts/" + a.app or manifest["source"].get(
        "helm", {}
    ).get("parameters"):
        p.error("unsupported Argo source or Helm overrides")
    docs = list(
        yaml.safe_load_all(
            subprocess.check_output(
                ["helm", "template", a.app, str(chart), "-n", ns, "-f", str(values)]
            )
        )
    )
    docs = [d for d in docs if d]
    managed = {(d["kind"].lower(), d["metadata"]["name"]) for d in docs}
    print(
        "Namespace:",
        ns,
        "| auto-sync:",
        manifest.get("syncPolicy", {}).get("automated", {}).get("enabled", "check policy"),
    )
    hosts = [
        h
        for d in docs
        if d["kind"] == "Ingress"
        for t in d["spec"].get("tls", [])
        for h in t["hosts"]
    ]
    print("Declared TLS hosts:", ", ".join(hosts) or "none")
    failed = False
    for kind, name, key in requirements(docs):
        if (kind, name) in managed:
            continue
        label = f"{kind}/{name}" + (f" [{key}]" if key else "")
        if not a.context:
            print("REQUIRED", label)
            continue
        template = "{{if .metadata.name}}ok{{end}}"
        if key:
            template = "{{if index .data " + json.dumps(key) + "}}ok{{end}}"
        r = subprocess.run(
            [
                "kubectl",
                "--context",
                a.context,
                "-n",
                ns,
                "get",
                kind,
                name,
                "--request-timeout=8s",
                "-o",
                "go-template=" + template,
            ],
            capture_output=True,
            check=False,
        )
        ok = r.returncode == 0 and r.stdout == b"ok"
        print("OK" if ok else "BLOCKED: check object/key and read permission:", label)
        failed |= not ok
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
