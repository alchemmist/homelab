"""Validate the internal production API contract against its database chart."""

import subprocess
from pathlib import Path

import pytest
import yaml

CHARTS = Path(__file__).resolve().parents[2] / "charts"


def render(name: str, *args: str, namespace: str = "boardgames") -> str:
    """Render without access to any production endpoints or credentials."""
    return subprocess.check_output(
        ["helm", "template", name, str(CHARTS / name), "-n", namespace, *args], text=True
    )


def test_production_api_guards() -> None:
    """Require an explicit production release and immutable package."""
    assert not render("boardgames-api").strip()
    with pytest.raises(subprocess.CalledProcessError):
        render("boardgames-api", "--set", "enabled=true", namespace="boardgames-dev")
    for key in ("image.digest=latest", "image.repository=other"):
        with pytest.raises(subprocess.CalledProcessError):
            render("boardgames-api", "--set", f"enabled=true,{key}")


def test_api_database_boundary() -> None:
    """Require isolated roles, verified TLS, restricted clients and no cover access."""
    db = render(
        "boardgames-db",
        "--set",
        "enabled=true,archive.endpoint=https://backup.example.org,archive.destination=s3://example/boardgames-prod/test",
    )
    cluster = next(doc for doc in yaml.safe_load_all(db) if doc["kind"] == "Cluster")
    spec = cluster["spec"]
    output = render("boardgames-api", "--set", "enabled=true")
    assert "boardgames-dev" not in output
    docs = {doc["kind"]: doc for doc in yaml.safe_load_all(output)}
    assert set(docs) == {"NetworkPolicy", "Deployment", "Service", "Job"}
    policy = docs["NetworkPolicy"]["spec"]
    assert (
        policy["egress"][1]["to"][0]["podSelector"]["matchLabels"]["cnpg.io/cluster"]
        == cluster["metadata"]["name"]
    )
    assert policy["ingress"][0]["from"][0]["podSelector"]["matchLabels"] == {
        "boardgames-prod-client": "smoke"
    }
    deploy = docs["Deployment"]["spec"]
    assert deploy["replicas"] == 1 and deploy["strategy"]["type"] == "Recreate"
    service = docs["Service"]["spec"]
    assert service["type"] == "ClusterIP"
    assert service["selector"] == deploy["template"]["metadata"]["labels"]
    assert docs["Job"]["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "Sync"
    images = set()
    for kind, secret in (
        ("Deployment", spec["managed"]["roles"][0]["passwordSecret"]),
        ("Job", spec["bootstrap"]["initdb"]["secret"]),
    ):
        pod = docs[kind]["spec"]["template"]["spec"]
        assert not pod["automountServiceAccountToken"]
        assert [v["secret"]["secretName"] for v in pod["volumes"] if "secret" in v] == [
            secret["name"]
        ]
        container = pod["containers"][0]
        images.add(container["image"])
        env = {item["name"]: item["value"] for item in container["env"]}
        assert env["PGSSLMODE"] == "verify-full"
        assert env["BOARDGAMES_COVERS_ENABLED"] == "false"
    assert len(images) == 1
