"""Check both optional patches against the repository worker and Service identities."""

import json
from pathlib import Path

import pytest
import yaml

from services.push_dispatch.sidecar import loopback_source, patches

ROOT = Path(__file__).resolve().parents[2]
IMAGE = (
    "harbor.socrat.alchemmist.xyz/homelab/push-dispatch@sha256:"
    "c9c121af15f89332c7fb32ac0c630dae8044773f3538acf361ba64435ceb5668"
)


@pytest.mark.parametrize(
    ("app", "secret"), [("wiki-openapi", "wiki-openapi"), ("blog-updates", "blog-updates-worker")]
)
def test_isolation(app: str, secret: str) -> None:
    tenant = app + "-worker"
    docs = {
        d["kind"]: d
        for d in yaml.safe_load_all((ROOT / "deploy" / app / "worker.yaml").read_text())
        if d and d["metadata"]["name"] == tenant
    }
    deployment, service = json.loads(json.dumps(patches(tenant, IMAGE)))
    for item in (deployment, service):
        assert item["metadata"] == docs[item["kind"]]["metadata"]
    labels = docs["Deployment"]["spec"]["template"]["metadata"]["labels"]
    assert labels["app"] == tenant
    assert "socrat.io/push-ledger" not in labels
    original = docs["Deployment"]["spec"]["template"]["spec"]
    assert original["containers"][0]["name"] == "worker"
    assert {"secretRef": {"name": secret}} in original["containers"][0]["envFrom"]
    assert docs["Service"]["spec"]["ports"] == [{"port": 8080, "targetPort": 8080}]
    assert service["spec"]["ports"] == [{"port": 8080, "targetPort": "handoff"}]
    assert deployment["spec"]["template"]["metadata"] == {
        "labels": {"socrat.io/push-ledger": tenant}
    }
    pod = deployment["spec"]["template"]["spec"]
    assert pod["imagePullSecrets"] == [{"name": "push-dispatch-harbor-pull"}]
    worker, gateway = pod["containers"]
    assert gateway["image"] == IMAGE
    assert "push-dispatch-harbor-pull" not in json.dumps([worker, gateway, pod["volumes"]])
    assert worker == {
        "name": "worker",
        "readinessProbe": None,
        "env": [{"name": "LISTEN_BIND", "value": "127.0.0.1"}],
    }
    assert gateway["ports"] == [{"name": "handoff", "containerPort": 8081}]
    assert "envFrom" not in gateway
    assert {e["name"] for e in gateway["env"]} == {
        "TENANT",
        "LISTEN_BIND",
        "WORKER_TOKEN",
        "DATABASE_URL",
    }
    assert pod["volumes"][0] == {"name": "code", "configMap": {"name": tenant + "-loopback-v1"}}
    assert {v["secret"]["secretName"] for v in pod["volumes"][1:]} == {
        "socrat-rabbitmq-" + tenant,
        tenant + "-ledger",
    }
    assert all(v["readOnly"] for v in gateway["volumeMounts"])
    assert "WRITE_ENABLED" not in json.dumps(deployment)


@pytest.mark.parametrize(
    ("tenant", "image"),
    [
        ("n8n", IMAGE),
        ("spi-triage", IMAGE),
        ("wiki-openapi-worker", "latest"),
        ("blog-updates-worker", IMAGE[:-64] + "a" * 64),
    ],
)
def test_invalid_target(tenant: str, image: str) -> None:
    with pytest.raises(ValueError):
        patches(tenant, image)


def test_unreviewed_module_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "stages.py").write_text("drift")
    with pytest.raises(ValueError, match="source drift"):
        loopback_source("blog-updates-worker", tmp_path)
