"""Exercise the dormant production database chart without a live archive."""

import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts/boardgames-db"
ARCHIVE = "archive.endpoint=https://backup.example.org,archive.destination=s3://test-bucket/boardgames-prod/test"


def render(*options: str, namespace: str = "boardgames") -> str:
    """Use Helm's actual namespace and value resolution."""
    return subprocess.check_output(
        ["helm", "template", "boardgames-db", str(CHART), "-n", namespace, *options],
        text=True,
    )


def test_dormant_by_default() -> None:
    """Keep the database out of both the public application and dev."""
    assert not render().strip()
    assert not any(
        "charts/boardgames-db" in path.read_text()
        for path in (ROOT / "deploy/argocd/apps").glob("*.yaml")
    )
    with pytest.raises(subprocess.CalledProcessError):
        render("--set", f"enabled=true,{ARCHIVE}", namespace="boardgames-dev")
    for settings in (
        "",
        f",{ARCHIVE.replace('https:', 'http:')}",
        f",{ARCHIVE.replace('prod', 'dev')}",
    ):
        with pytest.raises(subprocess.CalledProcessError):
            render("--set", f"enabled=true{settings}")


def test_archive_and_access_contract() -> None:
    """Bind WAL and scheduled base backups to the same isolated cluster."""
    output = render("--set", f"enabled=true,{ARCHIVE}")
    assert "boardgames-dev" not in output
    docs = list(yaml.safe_load_all(output))
    assert len(docs) == 4
    assert all(doc["metadata"]["namespace"] == "boardgames" for doc in docs)
    objects = {doc["kind"]: doc for doc in docs}
    db = objects["Cluster"]
    spec = db["spec"]
    assert spec["instances"] == 2
    assert spec["affinity"]["podAntiAffinityType"] == "required"
    assert not spec["enableSuperuserAccess"]
    assert spec["bootstrap"]["initdb"]["secret"]["name"] == "boardgames-prod-migrate-db"
    assert (
        spec["managed"]["roles"][0]["passwordSecret"]["name"]
        == "boardgames-prod-api-db"
    )
    policy = objects["NetworkPolicy"]["spec"]
    assert (
        policy["podSelector"]["matchLabels"]["cnpg.io/cluster"]
        == db["metadata"]["name"]
    )
    client = policy["ingress"][1]["from"][1]["podSelector"]
    assert client["matchLabels"]["app.kubernetes.io/part-of"] == "boardgames-prod"
    assert client["matchExpressions"][0]["values"] == [
        "boardgames-api",
        "boardgames-migrate",
    ]
    store = objects["ObjectStore"]
    plugin = spec["plugins"][0]
    assert plugin["isWALArchiver"]
    assert plugin["parameters"]["barmanObjectName"] == store["metadata"]["name"]
    backup = objects["ScheduledBackup"]["spec"]
    assert backup["cluster"]["name"] == db["metadata"]["name"]
    assert backup["immediate"] and backup["method"] == "plugin"
    assert backup["pluginConfiguration"]["name"] == plugin["name"]
