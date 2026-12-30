"""Verify manual production releases and database isolation."""

import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts/boardgames-db"


def render(*options: str, namespace: str = "boardgames") -> str:
    """Use Helm's actual namespace and value resolution."""
    return subprocess.check_output(
        ["helm", "template", "boardgames-db", str(CHART), "-n", namespace, *options],
        text=True,
    )


@pytest.mark.parametrize("name", ["boardgames-db", "boardgames-api"])
def test_manual_production_release(name: str) -> None:
    """Keep both production releases manual and independent of dev."""
    app = yaml.safe_load((ROOT / f"deploy/argocd/apps/{name}.yaml").read_text())["spec"]
    assert app["syncPolicy"] == {"syncOptions": ["FailOnSharedResource=true"]}
    assert app["destination"]["namespace"] == "boardgames"
    assert app["source"]["path"] == f"charts/{name}"
    values = ROOT / f"deploy/{name}/values.yaml"
    assert app["source"]["helm"]["valueFiles"] == [f"../../deploy/{name}/values.yaml"]
    assert yaml.safe_load(values.read_text())["enabled"] is True


def test_replication_and_access_contract() -> None:
    """Keep replication independent of object storage and backup controllers."""
    assert not render().strip()
    with pytest.raises(subprocess.CalledProcessError):
        render("--set", "enabled=true", namespace="boardgames-dev")
    output = render("-f", str(ROOT / "deploy/boardgames-db/values.yaml"))
    assert "boardgames-dev" not in output
    docs = list(yaml.safe_load_all(output))
    assert len(docs) == 2
    assert all(doc["metadata"]["namespace"] == "boardgames" for doc in docs)
    objects = {doc["kind"]: doc for doc in docs}
    db = objects["Cluster"]
    spec = db["spec"]
    assert spec["instances"] == 2
    assert spec["affinity"]["podAntiAffinityType"] == "required"
    assert not spec["enableSuperuserAccess"]
    assert spec["bootstrap"]["initdb"]["secret"]["name"] == "boardgames-prod-migrate-db"
    assert spec["managed"]["roles"][0]["passwordSecret"]["name"] == "boardgames-prod-api-db"
    policy = objects["NetworkPolicy"]["spec"]
    assert policy["podSelector"]["matchLabels"]["cnpg.io/cluster"] == db["metadata"]["name"]
    client = policy["ingress"][1]["from"][1]["podSelector"]
    assert client["matchLabels"]["app.kubernetes.io/part-of"] == "boardgames-prod"
    assert client["matchExpressions"][0]["values"] == [
        "boardgames-api",
        "boardgames-migrate",
    ]
    assert "plugins" not in spec and "backup" not in spec
