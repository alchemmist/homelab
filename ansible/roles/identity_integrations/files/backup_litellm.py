"""Read-only pre-SSO snapshot; stdout is consumed only by local AES-GCM encryption."""

import io
import json
import os
import re
import subprocess
import sys
import tarfile

os.environ["K3S_CONFIG_FILE"] = "/dev/null"
os.umask(0o077)
PG = ["kubectl", "--kubeconfig", "/etc/rancher/k3s/k3s.yaml", "-n", "postgres"]


def current_primary() -> str:
    """Require a stable CNPG primary and a matching sole ready writer endpoint."""
    status = json.loads(
        subprocess.check_output(
            [*PG, "get", "cluster.postgresql.cnpg.io", "pg-common", "-o", "json"], timeout=15
        )
    )["status"]
    primary = status.get("currentPrimary")
    if (
        not isinstance(primary, str)
        or not re.fullmatch(r"pg-common-[1-9][0-9]*", primary)
        or status.get("targetPrimary") != primary
    ):
        msg = "Missing or changing pg-common primary"
        raise RuntimeError(msg)
    slices = json.loads(
        subprocess.check_output(
            [
                *PG,
                "get",
                "endpointslices.discovery.k8s.io",
                "-l",
                "kubernetes.io/service-name=pg-common-rw",
                "-o",
                "json",
            ],
            timeout=15,
        )
    )
    ready = [
        ep.get("targetRef", {})
        for item in slices["items"]
        for ep in item["endpoints"]
        if ep.get("conditions", {}).get("ready") is True
    ]
    if (
        len(ready) != 1
        or ready[0].get("kind") != "Pod"
        or ready[0].get("name") != primary
        or ready[0].get("namespace") != "postgres"
    ):
        msg = "pg-common writer endpoint mismatch"
        raise RuntimeError(msg)
    return primary


KUBE = ["kubectl", "--kubeconfig", "/etc/rancher/k3s/k3s.yaml", "-n", "llm"]


def get(*args: str) -> bytes:
    """Read a named application resource for the encrypted archive."""
    return subprocess.check_output([*KUBE, *args], timeout=180)


primary = current_primary()
dump = subprocess.check_output(
    [
        *PG,
        "exec",
        primary,
        "-c",
        "postgres",
        "--",
        "pg_dump",
        "-U",
        "postgres",
        "-d",
        "litellm",
        "-Fc",
    ],
    timeout=180,
)
if not dump.startswith(b"PGDMP") or current_primary() != primary:
    msg = "Invalid LiteLLM dump or changed primary"
    raise RuntimeError(msg)
files = {
    "database.dump": dump,
    "deployment.json": get("get", "deployment", "litellm", "-o", "json"),
    "config.json": get("get", "configmap", "litellm-config", "-o", "json"),
    "secrets.json": get("get", "secret", "litellm-env", "litellm-pg-common", "-o", "json"),
}
oidc = get("get", "secret", "socrat-authentik-litellm", "--ignore-not-found", "-o", "json")
if oidc.strip():
    files["oidc-secret.json"] = oidc
archive = io.BytesIO()
with tarfile.open(fileobj=archive, mode="w:gz") as tar:
    for name, data in files.items():
        info = tarfile.TarInfo(name)
        info.size = len(data)
        info.mode = 0o600
        tar.addfile(info, io.BytesIO(data))
sys.stdout.buffer.write(archive.getvalue())
