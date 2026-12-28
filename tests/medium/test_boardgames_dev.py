"""Check the isolated Boardgames release without registry or cluster access."""

import os
import subprocess
from configparser import ConfigParser
from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).resolve().parents[2] / "charts" / "boardgames-dev"
DEV = "boardgames-dev"
DIGEST = "sha256:" + "a" * 64


def render(namespace: str, *settings: str) -> str:
    """Render overrides through the same Helm interface as Argo CD."""
    return subprocess.check_output(
        ["helm", "template", DEV, str(CHART), "-n", namespace, *settings], text=True
    )


def test_bootstrap_scope() -> None:
    """Only the namespace reconciles automatically; the API stays unregistered."""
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
    for namespace, digest in ((DEV, "latest"), (DEV, ""), ("boardgames", DIGEST)):
        with pytest.raises(subprocess.CalledProcessError):
            render(namespace, "--set", f"enabled=true,imageDigest={digest}")


def test_release_feed(tmp_path: Path) -> None:
    """Exercise the digest-only Git generator expression with Helm's Go templates."""
    candidate = CHART.parents[1] / "deploy/boardgames-dev/application-set.yaml"
    text = candidate.read_text()
    spec = yaml.safe_load(text)["spec"]
    assert spec["generators"] == [
        {
            "git": {
                "repoURL": "https://github.com/Antropophag/my-boardgames.git",
                "revision": "api-dev",
                "files": [{"path": "release.json"}],
            }
        }
    ]
    template = spec["template"]["spec"]
    assert template["destination"]["namespace"] == DEV
    assert template["source"]["path"] == "charts/boardgames-dev"
    assert template["syncPolicy"]["automated"]["prune"] is False
    (parameter,) = template["source"]["helm"]["parameters"]
    assert parameter["name"] == "imageDigest"
    expression = parameter["value"]
    assert text.count("{{") == expression.count("{{")
    (tmp_path / "Chart.yaml").write_text((CHART / "Chart.yaml").read_text())
    (tmp_path / "templates").mkdir()
    (tmp_path / "templates/check.yaml").write_text(
        "apiVersion: v1\nkind: ConfigMap\nmetadata: {name: test}\ndata:\n  digest: "
        "{{ with .Values }}" + expression + "{{ end }}\n"
    )
    for value in (DIGEST, DIGEST + ",enabled=false", "latest"):
        (tmp_path / "values.yaml").write_text(yaml.safe_dump({"imageDigest": value}))
        result = subprocess.run(
            ["helm", "template", str(tmp_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if value == DIGEST:
            assert result.returncode == 0
            assert yaml.safe_load(result.stdout)["data"]["digest"] == DIGEST
        else:
            assert result.returncode != 0
            assert "invalid API digest" in result.stderr


def test_dev_release() -> None:
    """Keep the migration ahead of the internal API and separate their credentials."""
    manifests = list(yaml.safe_load_all(render(DEV, "--set", f"enabled=true,imageDigest={DIGEST}")))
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
        assert container["image"] == f"ghcr.io/antropophag/my-boardgames-api@{DIGEST}"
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
