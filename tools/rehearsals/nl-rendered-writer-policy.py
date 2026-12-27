#!/usr/bin/env python3
"""Server dry-runs in one disposable voter, using actual Argo Helm inputs."""

import copy
import json
import subprocess
import time
from pathlib import Path
from typing import cast

import yaml

ROOT = Path(__file__).resolve().parents[2]
REMOTE = ["limactl", "shell", "ingress-cni-evening", "--", "sudo", "-n"]
K = [
    *REMOTE,
    "k3s",
    "kubectl",
    "--kubeconfig=/var/tmp/real-writer.snNve0nj/k",
    "--request-timeout=12s",
]


def render(name: str, kind: str, *extra: str) -> "dict[str, object]":
    """Render one reviewed Argo app into its admission-probe Pod document."""
    document = cast(
        "dict[str, object]", yaml.safe_load((ROOT / f"deploy/argocd/apps/{name}.yaml").read_text())
    )
    app = cast("dict[str, object]", document["spec"])
    src = cast("dict[str, object]", app["source"])
    destination = cast("dict[str, object]", app["destination"])
    ns = cast("str", destination["namespace"])
    h = cast("dict[str, object]", src["helm"])
    path = ROOT / cast("str", src["path"])
    if h.get("parameters"):
        message = "inline helm parameters are not part of the reviewed shape"
        raise RuntimeError(message)
    cmd = ["helm", "template", cast("str", h["releaseName"]), str(path), "-n", ns]
    for value in cast("list[object]", h.get("valueFiles", [])):
        cmd += ["-f", str(path / cast("str", value))]
    [row] = [
        cast("dict[str, object]", o)
        for o in yaml.safe_load_all(subprocess.check_output([*cmd, *extra]))
        if isinstance(o, dict) and o.get("kind") == kind
    ]
    rendered_spec = cast("dict[str, object]", row["spec"])
    template = cast("dict[str, object]", rendered_spec["template"])
    metadata = cast("dict[str, object]", template["metadata"])
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {**metadata, "namespace": ns, "name": "admission-probe"},
        "spec": template["spec"],
    }


def probe(pod: "dict[str, object]", *, accepted: bool) -> None:
    """Server dry-run the probe Pod and refuse any other admission outcome."""
    p = subprocess.run(
        [*K, "create", "--dry-run=server", "-f", "-"],
        input=json.dumps(pod),
        text=True,
        capture_output=True,
        timeout=20,
        check=False,
    )
    if (p.returncode == 0) != accepted or (
        not accepted and "nl-writer-mount-requires-reviewed-gate" not in p.stderr
    ):
        raise RuntimeError(p.stderr)


if __name__ == "__main__":
    if (
        subprocess.check_output([*REMOTE, "hostname"], text=True).strip()
        != "lima-ingress-cni-evening"
    ):
        message = "rehearsal must run on the Lima ingress guest"
        raise RuntimeError(message)
    current = render("x-ui", "Deployment")
    gated = render("x-ui", "Deployment", "--set", "writerInterlock=true")
    neighbor = render("node-exporter", "DaemonSet")
    probe(current, accepted=True)
    probe(neighbor, accepted=True)
    subprocess.run(
        [*K, "create", "-f", "-"],
        input=(ROOT / "tools/rehearsals/fixtures/nl-rendered-writer-policy.yaml").read_bytes(),
        check=True,
    )

    for _ in range(30):
        p = subprocess.run(
            [*K, "create", "--dry-run=server", "-f", "-"],
            input=json.dumps(current),
            text=True,
            capture_output=True,
            check=False,
        )
        if "nl-writer-mount-requires-reviewed-gate" in p.stderr:
            break
        time.sleep(0.25)
    probe(current, accepted=False)
    probe(gated, accepted=True)
    probe(neighbor, accepted=True)

    def as_mapping(value: object) -> "dict[str, object]":
        """Narrow one decoded JSON/YAML node to its reviewed mapping shape."""
        return cast("dict[str, object]", value)

    wrong = copy.deepcopy(gated)
    lock = as_mapping(
        next(
            volume
            for volume in cast("list[object]", as_mapping(wrong["spec"])["volumes"])
            if as_mapping(volume)["name"] == "writer-lock"
        )
    )
    host_path = as_mapping(lock["hostPath"])
    host_path["path"] = cast("str", host_path["path"]) + ".other"
    probe(wrong, accepted=False)
    writable = copy.deepcopy(neighbor)
    wspec = as_mapping(writable["spec"])
    volume = next(
        item
        for item in cast("list[object]", wspec["volumes"])
        if as_mapping(as_mapping(item).get("hostPath", {})).get("path") == "/"
    )
    container = as_mapping(cast("list[object]", wspec["containers"])[0])
    mount = next(
        m
        for m in cast("list[object]", container["volumeMounts"])
        if as_mapping(m)["name"] == as_mapping(volume)["name"]
    )
    as_mapping(mount)["readOnly"] = False
    probe(writable, accepted=False)
    print(
        "Rendered stale primary and wrong lock denied; "
        "gated primary and read-only node-exporter admitted; "
        "writable root denied"
    )
