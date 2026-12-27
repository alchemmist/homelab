"""Check the isolated Boardgames release without registry or cluster access."""

import subprocess
from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).resolve().parents[2] / "charts" / "boardgames-stage"
STAGE = "boardgames-stage"
DIGEST = "sha256:" + "a" * 64


def render(namespace: str, *settings: str) -> str:
    """Render overrides through the same Helm interface as Argo CD."""
    return subprocess.check_output(
        ["helm", "template", STAGE, str(CHART), "-n", namespace, *settings], text=True
    )


def test_stage_requires_explicit_target_and_pin() -> None:
    """A default render has no resources and activation fails closed."""
    assert not render(STAGE).strip()
    for namespace, digest in ((STAGE, "latest"), (STAGE, ""), ("boardgames", DIGEST)):
        with pytest.raises(subprocess.CalledProcessError):
            render(namespace, "--set", f"enabled=true,imageDigest={digest}")


def test_stage_release() -> None:
    """Keep the migration ahead of the internal API and separate their credentials."""
    manifests = list(
        yaml.safe_load_all(render(STAGE, "--set", f"enabled=true,imageDigest={DIGEST}"))
    )
    assert sorted(item["kind"] for item in manifests) == [
        "Deployment",
        "Job",
        "NetworkPolicy",
        "Service",
    ]
    assert all(item["metadata"]["namespace"] == STAGE for item in manifests)
    objects = {item["kind"]: item for item in manifests}
    assert objects["Service"]["spec"]["type"] == "ClusterIP"
    annotations = objects["Job"]["metadata"]["annotations"]
    assert annotations["argocd.argoproj.io/hook"] == "Sync"
    assert annotations["argocd.argoproj.io/sync-wave"] == "-1"
    for kind, role in (("Deployment", "api"), ("Job", "migrate")):
        pod = objects[kind]["spec"]["template"]["spec"]
        assert pod["automountServiceAccountToken"] is False
        (container,) = pod["containers"]
        assert (
            container["image"]
            == f"harbor.socrat.alchemmist.xyz/homelab/boardgames-api@{DIGEST}"
        )
        env = {entry["name"]: entry for entry in container["env"]}
        assert env["DATABASE_URL"]["value"] == "postgresql+psycopg://"
        assert env["PGSERVICEFILE"]["value"] == "/etc/pg-service/pg_service.conf"
        volumes = {volume["name"]: volume for volume in pod["volumes"]}
        assert (
            volumes["postgres-service"]["secret"]["secretName"]
            == f"boardgames-{role}-db"
        )
        assert env["PGSSLMODE"]["value"] == "verify-full"
        if kind == "Job":
            assert container["command"] == ["alembic", "upgrade", "head"]
        else:
            assert container["readinessProbe"]["httpGet"]["path"] == "/readyz"
            assert container["livenessProbe"]["httpGet"]["path"] == "/healthz"
