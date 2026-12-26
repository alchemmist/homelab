"""Check the worker budget at the Kosm Argo CD render boundary."""

import subprocess
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_kosm_challenge_worker_budget() -> None:
    """Keep BIND concurrency independent of the number of CPUs visible on the host."""
    stack = tomllib.loads((ROOT / "kosm.toml").read_text())
    path = ROOT / stack["kosm"]["path"]
    rendered = subprocess.check_output(["kubectl", "kustomize", str(path)], text=True)
    (authority,) = (
        doc
        for doc in yaml.safe_load_all(rendered)
        if doc
        and doc["kind"] == "Deployment"
        and doc["metadata"]["name"] == "kosm-acme-dns"
    )
    assert authority["metadata"]["namespace"] == "kosm-test"
    (container,) = authority["spec"]["template"]["spec"]["containers"]
    assert container["name"] == "named"
    assert container["command"] == ["/bin/sh", "-ec"]
    (script,) = container["args"]
    assert script.strip().splitlines()[-1].split() == [
        "exec",
        "named",
        "-g",
        "-n",
        "1",
        "-c",
        "/config/named.conf",
    ]
    assert container["resources"]["limits"]["memory"] == "128Mi"
    assert container["resources"]["limits"]["cpu"] == "250m"
    assert "SOA" in container["readinessProbe"]["exec"]["command"][-1]
