"""Server dry-runs in one disposable voter, using actual Argo Helm inputs."""

import copy
import json
from pathlib import Path
import subprocess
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


def render(name, kind, *extra):
    app = yaml.safe_load((ROOT / f"deploy/argocd/apps/{name}.yaml").read_text())["spec"]
    src = app["source"]
    ns = app["destination"]["namespace"]
    h = src["helm"]
    path = ROOT / src["path"]
    assert not h.get("parameters")
    cmd = ["helm", "template", h["releaseName"], str(path), "-n", ns]
    for value in h.get("valueFiles", []):
        cmd += ["-f", str(path / value)]
    [row] = [
        o
        for o in yaml.safe_load_all(subprocess.check_output([*cmd, *extra]))
        if o and o["kind"] == kind
    ]
    t = row["spec"]["template"]
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {**t["metadata"], "namespace": ns, "name": "admission-probe"},
        "spec": t["spec"],
    }


def probe(pod, accepted):
    p = subprocess.run(
        [*K, "create", "--dry-run=server", "-f", "-"],
        input=json.dumps(pod),
        text=True,
        capture_output=True,
        timeout=20,
    )
    if (p.returncode == 0) != accepted or (
        not accepted and "nl-writer-mount-requires-reviewed-gate" not in p.stderr
    ):
        raise RuntimeError(p.stderr)


if __name__ == "__main__":
    assert (
        subprocess.check_output([*REMOTE, "hostname"], text=True).strip()
        == "lima-ingress-cni-evening"
    )
    current = render("x-ui", "Deployment")
    gated = render("x-ui", "Deployment", "--set", "writerInterlock=true")
    neighbor = render("node-exporter", "DaemonSet")
    probe(current, True)
    probe(neighbor, True)
    subprocess.run(
        [*K, "create", "-f", "-"],
        input=(
            ROOT / "tools/rehearsals/fixtures/nl-rendered-writer-policy.yaml"
        ).read_bytes(),
        check=True,
    )
    import time

    for _ in range(30):
        p = subprocess.run(
            [*K, "create", "--dry-run=server", "-f", "-"],
            input=json.dumps(current),
            text=True,
            capture_output=True,
        )
        if "nl-writer-mount-requires-reviewed-gate" in p.stderr:
            break
        time.sleep(0.25)
    probe(current, False)
    probe(gated, True)
    probe(neighbor, True)
    wrong = copy.deepcopy(gated)
    next(v for v in wrong["spec"]["volumes"] if v["name"] == "writer-lock")["hostPath"][
        "path"
    ] += ".other"
    probe(wrong, False)
    writable = copy.deepcopy(neighbor)
    v = next(
        v
        for v in writable["spec"]["volumes"]
        if v.get("hostPath", {}).get("path") == "/"
    )
    next(
        m
        for m in writable["spec"]["containers"][0]["volumeMounts"]
        if m["name"] == v["name"]
    )["readOnly"] = False
    probe(writable, False)
    print(
        "Rendered stale primary and wrong lock denied; gated primary and read-only node-exporter admitted; writable root denied"
    )
