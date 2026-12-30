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
    resources = list(
        yaml.safe_load_all(
            render("postgres-platform", "--set", "enabled=true", namespace="postgres")
        )
    )
    cluster = next(
        doc
        for doc in resources
        if doc and doc["kind"] == "Cluster" and doc["metadata"]["name"] == "pg-common"
    )
    roles = {r["name"]: r for r in cluster["spec"]["managed"]["roles"]}
    ingress = next(
        doc["spec"]
        for doc in resources
        if doc and doc["metadata"]["name"] == "pg-common-boardgames"
    )
    peer = ingress["ingress"][0]["from"][0]
    assert peer["namespaceSelector"]["matchLabels"] == {"kubernetes.io/metadata.name": "boardgames"}
    assert peer["podSelector"]["matchLabels"] == {"app.kubernetes.io/part-of": "boardgames-prod"}
    assert peer["podSelector"]["matchExpressions"][0]["values"] == [
        "boardgames-api",
        "boardgames-migrate",
    ]
    output = render(
        "boardgames-api", "-f", str(CHARTS.parent / "deploy/boardgames-api/values.yaml")
    )
    assert output == render("boardgames-api", "--set", "enabled=true")
    assert "boardgames-dev" not in output
    docs = {doc["kind"]: doc for doc in yaml.safe_load_all(output)}
    assert set(docs) == {"NetworkPolicy", "Deployment", "Service", "Job"}
    policy = docs["NetworkPolicy"]["spec"]
    destination = policy["egress"][1]["to"][0]
    assert destination["namespaceSelector"]["matchLabels"] == {
        "kubernetes.io/metadata.name": "postgres"
    }
    assert (
        destination["podSelector"]
        == ingress["podSelector"]
        == {"matchLabels": {"cnpg.io/cluster": "pg-common", "cnpg.io/instanceRole": "primary"}}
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
        ("Deployment", roles["boardgames_api"]["passwordSecret"]),
        ("Job", roles["boardgames_migrator"]["passwordSecret"]),
    ):
        pod = docs[kind]["spec"]["template"]["spec"]
        assert not pod["automountServiceAccountToken"]
        assert {"name": "postgres-ca", "configMap": {"name": "pg-common-ca"}} in pod["volumes"]
        assert [v["secret"]["secretName"] for v in pod["volumes"] if "secret" in v] == [
            secret["name"]
        ]
        container = pod["containers"][0]
        images.add(container["image"])
        env = {item["name"]: item["value"] for item in container["env"]}
        assert env["PGSSLMODE"] == "verify-full"
        assert env["BOARDGAMES_COVERS_ENABLED"] == "false"
    assert len(images) == 1
