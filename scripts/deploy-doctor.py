#!/usr/bin/env python3
"""Read-only first-release checks. Never print Secret objects or their values."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def containers(node):
    if isinstance(node, dict):
        if "containers" in node:
            yield node
        for value in node.values():
            yield from containers(value)
    elif isinstance(node, list):
        for value in node:
            yield from containers(value)


def requirements(docs):
    refs = set()
    for doc in docs:
        for pod in containers(doc):
            for pull in pod.get("imagePullSecrets", []):
                refs.add(("secret", pull["name"], ".dockerconfigjson"))
            for vol in pod.get("volumes", []):
                for field, kind, name in [
                    ("configMap", "configmap", "name"),
                    ("secret", "secret", "secretName"),
                ]:
                    if field in vol and not vol[field].get("optional"):
                        refs.add((kind, vol[field][name], ""))
                        for item in vol[field].get("items", []):
                            refs.add((kind, vol[field][name], item["key"]))
            for c in pod["containers"] + pod.get("initContainers", []):
                for env in c.get("env", []):
                    for field, kind in [
                        ("secretKeyRef", "secret"),
                        ("configMapKeyRef", "configmap"),
                    ]:
                        ref = env.get("valueFrom", {}).get(field)
                        if ref and not ref.get("optional"):
                            refs.add((kind, ref["name"], ref["key"]))
    return sorted(refs)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("app")
    p.add_argument(
        "--context", help="also check live objects in this explicit kubectl context"
    )
    a = p.parse_args()
    if not re.fullmatch("[a-z][a-z0-9-]{0,40}", a.app):
        p.error("invalid application name")
    chart = ROOT / "charts" / a.app
    values = ROOT / "deploy" / a.app / "values.yaml"
    manifest = yaml.safe_load(
        (ROOT / "deploy/argocd/apps" / (a.app + ".yaml")).read_text()
    )["spec"]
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
        manifest.get("syncPolicy", {})
        .get("automated", {})
        .get("enabled", "check policy"),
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
        # Only a boolean marker reaches stdout, never contents (including on errors).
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
