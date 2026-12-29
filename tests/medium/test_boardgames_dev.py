"""Check the isolated Boardgames release without registry or cluster access."""

import os
import re
import subprocess
from configparser import ConfigParser
from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).resolve().parents[2] / "charts" / "boardgames-dev"
DEV = "boardgames-dev"
VALUES = CHART.parents[1] / "deploy/boardgames-dev/values.yaml"


def render(namespace: str, *settings: str) -> str:
    """Render overrides through the same Helm interface as Argo CD."""
    return subprocess.check_output(
        ["helm", "template", DEV, str(CHART), "-n", namespace, *settings], text=True
    )


def test_bootstrap_scope() -> None:
    """Only the namespace reconciles automatically; database sync remains manual."""
    root = CHART.parents[1]
    apps = root / "deploy/argocd/apps"
    for component in ("namespace", "database"):
        name = f"{DEV}-{component}"
        application = yaml.safe_load((apps / f"{name}.yaml").read_text())
        assert application["metadata"] == {"name": name, "namespace": "argocd"}
        spec = application["spec"]
        assert spec["destination"] == {"namespace": DEV, "server": "https://kubernetes.default.svc"}
        assert spec["source"] == {
            "repoURL": "https://github.com/alchemmist/homelab.git",
            "targetRevision": "main",
            "path": f"deploy/{DEV}/{component}",
        }
        policy = spec["syncPolicy"]
        assert policy["syncOptions"] == ["FailOnSharedResource=true"]
        resources = [
            doc
            for path in (root / spec["source"]["path"]).glob("*.yaml")
            for doc in yaml.safe_load_all(path.read_text())
        ]
        if component == "database":
            assert "automated" not in policy
            assert sorted(doc["kind"] for doc in resources) == ["Cluster", "NetworkPolicy"]
            assert all(doc["metadata"]["namespace"] == DEV for doc in resources)
        else:
            assert policy["automated"] == {"prune": False, "selfHeal": True}
            (namespace,) = resources
            assert namespace["kind"] == "Namespace"
            assert namespace["metadata"]["name"] == DEV
            assert (
                namespace["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]
                == "Prune=false,Delete=false"
            )


def test_empty_password_fails_closed(tmp_path: Path) -> None:
    """Reject a successful generator that returns no entropy and clean up."""
    generator = tmp_path / "openssl"
    generator.write_text("#!/bin/sh\nexit 0\n")
    generator.chmod(0o700)
    result = subprocess.run(
        ["bash", str(CHART.parents[1] / "scripts/boardgames/dev-credentials.sh")],
        env={**os.environ, "TMPDIR": str(tmp_path), "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode != 0
    assert not result.stdout
    assert "Invalid password generator output" in result.stderr
    assert not list(tmp_path.glob("boardgames-dev.*"))


def test_database_bootstrap(tmp_path: Path) -> None:
    """Keep role-specific libpq files and CNPG credentials in agreement."""
    root = CHART.parents[1]
    database = root / "deploy/boardgames-dev/database"
    cluster = yaml.safe_load((database / "cluster.yaml").read_text())
    assert cluster["metadata"] == {"name": DEV, "namespace": DEV}
    spec = cluster["spec"]
    assert (
        spec["imageName"]
        == yaml.safe_load((CHART.parent / "postgres-platform/values.yaml").read_text())["imageName"]
    )
    assert spec["enableSuperuserAccess"] is False
    bootstrap = spec["bootstrap"]["initdb"]
    assert bootstrap["owner"] == "boardgames_migrator"
    (api,) = spec["managed"]["roles"]
    assert api["name"] == "boardgames_api"
    assert not any(api[key] for key in ("superuser", "createdb", "createrole", "bypassrls"))
    credentials = Path(
        subprocess.check_output(
            ["bash", str(root / "scripts/boardgames/dev-credentials.sh")],
            env={**os.environ, "TMPDIR": str(tmp_path)},
            text=True,
        ).strip()
    )
    assert credentials.parent == tmp_path
    assert credentials.stat().st_mode & 0o777 == 0o700
    for secret, role in (
        (bootstrap["secret"], bootstrap["owner"]),
        (api["passwordSecret"], api["name"]),
    ):
        folder = credentials / secret["name"]
        for path in folder.iterdir():
            assert path.stat().st_mode & 0o777 == 0o600
        service = ConfigParser()
        service.read(folder / "pg_service.conf")
        assert service["boardgames"]["host"] == f"{DEV}-rw.{DEV}.svc"
        assert service["boardgames"]["dbname"] == bootstrap["database"]
        assert service["boardgames"]["user"] == role == (folder / "username").read_text()
        assert service["boardgames"]["password"] == (folder / "password").read_text()


def test_dev_requires_explicit_target_and_pin() -> None:
    """A default render has no resources and activation fails closed."""
    assert not render(DEV).strip()
    with pytest.raises(subprocess.CalledProcessError):
        render("boardgames", "-f", str(VALUES))
    for override in ("image.digest=latest", "image.digest=", "image.repository=other"):
        with pytest.raises(subprocess.CalledProcessError):
            render(DEV, "-f", str(VALUES), "--set-string", override)


def test_manual_api_registration() -> None:
    """Use reviewed local values only; no automatic migration on registration."""
    path = CHART.parents[1] / "deploy/argocd/apps/boardgames-dev.yaml"
    app = yaml.safe_load(path.read_text())
    assert app["kind"] == "Application"
    assert app["metadata"] == {"name": DEV, "namespace": "argocd"}
    spec = app["spec"]
    assert spec["project"] == "default"
    assert spec["destination"] == {"namespace": DEV, "server": "https://kubernetes.default.svc"}
    assert spec["syncPolicy"] == {"syncOptions": ["FailOnSharedResource=true"]}
    assert spec["source"] == {
        "repoURL": "https://github.com/alchemmist/homelab.git",
        "targetRevision": "main",
        "path": "charts/boardgames-dev",
        "helm": {
            "releaseName": DEV,
            "parameters": [],
            "valueFiles": ["../../deploy/boardgames-dev/values.yaml"],
        },
    }
    image = yaml.safe_load(VALUES.read_text())["image"]
    assert image == yaml.safe_load((CHART / "values.yaml").read_text())["image"]
    assert re.fullmatch(r"[0-9a-f]{40}", image["tag"])
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", image["digest"])


def test_dev_release() -> None:
    """Keep the migration ahead of the internal API and separate their credentials."""
    digest = yaml.safe_load(VALUES.read_text())["image"]["digest"]
    manifests = list(yaml.safe_load_all(render(DEV, "-f", str(VALUES))))
    assert sorted(item["kind"] for item in manifests) == [
        "Deployment",
        "Job",
        "NetworkPolicy",
        "Service",
    ]
    assert all(item["metadata"]["namespace"] == DEV for item in manifests)
    objects = {item["kind"]: item for item in manifests}
    assert objects["Service"]["spec"]["type"] == "ClusterIP"
    annotations = objects["Job"]["metadata"]["annotations"]
    assert annotations["argocd.argoproj.io/hook"] == "Sync"
    assert annotations["argocd.argoproj.io/sync-wave"] == "-1"
    assert (
        annotations["argocd.argoproj.io/hook-delete-policy"] == "BeforeHookCreation,HookSucceeded"
    )
    job = objects["Job"]["spec"]
    assert "ttlSecondsAfterFinished" not in job
    assert job["activeDeadlineSeconds"] == 600
    for kind, role in (("Deployment", "api"), ("Job", "migrate")):
        pod = objects[kind]["spec"]["template"]["spec"]
        assert pod["automountServiceAccountToken"] is False
        assert "imagePullSecrets" not in pod
        (container,) = pod["containers"]
        assert container["image"] == f"ghcr.io/antropophag/my-boardgames-api@{digest}"
        env = {entry["name"]: entry for entry in container["env"]}
        assert env["DATABASE_URL"]["value"] == "postgresql+psycopg://"
        assert env["PGSERVICEFILE"]["value"] == "/etc/pg-service/pg_service.conf"
        volumes = {volume["name"]: volume for volume in pod["volumes"]}
        assert volumes["postgres-service"]["secret"]["secretName"] == f"boardgames-{role}-db"
        assert env["PGSSLMODE"]["value"] == "verify-full"
        if kind == "Job":
            assert container["command"] == ["alembic", "upgrade", "head"]
        else:
            assert container["readinessProbe"]["httpGet"]["path"] == "/readyz"
            assert container["livenessProbe"]["httpGet"]["path"] == "/healthz"
