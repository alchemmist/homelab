"""Stream a pre-OIDC Harbor snapshot to the encryption process, never to logs."""

import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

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


root = Path.home() / ".cache/homelab-harbor"
k = ["kubectl", "--kubeconfig", "/etc/rancher/k3s/k3s.yaml", "-n", "harbor"]
with tempfile.TemporaryDirectory(dir=root) as work:
    p = Path(work)
    primary = current_primary()
    with (p / "database.dump").open("w+b") as f:
        subprocess.run(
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
                "registry",
                "-Fc",
            ],
            stdout=f,
            check=True,
        )
        f.seek(0)
        if f.read(5) != b"PGDMP" or current_primary() != primary:
            msg = "Invalid registry dump or changed primary"
            raise RuntimeError(msg)
    with (p / "registry.tar").open("wb") as tar_stream:
        subprocess.run(
            [
                *k,
                "exec",
                "deployment/harbor-registry",
                "-c",
                "registry",
                "--",
                "tar",
                "-C",
                "/storage",
                "-cf",
                "-",
                ".",
            ],
            stdout=tar_stream,
            check=True,
        )
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as tar:
        for name in ["private-values.json", "ci-push.json", "cluster-pull.json", "values.yaml"]:
            tar.add(root / name, arcname=name)
        for name in ["database.dump", "registry.tar"]:
            tar.add(p / name, arcname=name)
