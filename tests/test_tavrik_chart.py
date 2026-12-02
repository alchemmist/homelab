"""Offline acceptance contracts for Tavrik's inactive pilot bootstrap."""

import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
import yaml

if TYPE_CHECKING:
    from tests.tavrik_contract import Node

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "charts/tavrik"
RELEASE = ROOT / "deploy/tavrik/values.yaml"
NETWORK_POLICY_COUNT = 2


def render(*overrides: str, release: bool = True) -> list["Node"]:
    """Render the public Helm interface without cluster access."""
    command = ["helm", "template", "tavrik", str(CHART), "--namespace", "tavrik"]
    if release:
        command += ["-f", str(RELEASE)]
    for override in overrides:
        command += ["--set", override]
    result = subprocess.run(command, capture_output=True, text=True, timeout=30, check=True)
    return [cast("Node", item) for item in yaml.safe_load_all(result.stdout) if item]


def object_named(objects: list["Node"], kind: str, name: str) -> "Node":
    """Find one Kubernetes object by its externally visible identity."""
    return next(obj for obj in objects if obj["kind"] == kind and obj["metadata"]["name"] == name)


@pytest.mark.parametrize("release", [False, True])
def test_persistent_data_is_explicit_retained_hdd(*, release: bool) -> None:
    objects = render(release=release)
    claims = {
        obj["metadata"]["name"]: obj for obj in objects if obj["kind"] == "PersistentVolumeClaim"
    }
    assert set(claims) == {"tavrik-photos", "tavrik-database", "tavrik-runtime"}
    for name, size in [("photos", "20Gi"), ("database", "5Gi"), ("runtime", "1Gi")]:
        claim = claims["tavrik-" + name]
        assert claim["spec"]["storageClassName"] == "local-hdd"
        assert claim["spec"]["accessModes"] == ["ReadWriteOnce"]
        assert claim["spec"]["resources"]["requests"]["storage"] == size
        annotations = claim["metadata"]["annotations"]
        assert annotations["helm.sh/resource-policy"] == "keep"
        assert "Prune=false" in annotations["argocd.argoproj.io/sync-options"]
        assert "Delete=false" in annotations["argocd.argoproj.io/sync-options"]
    for item in (obj for obj in objects if obj["kind"] == "Deployment"):
        assert item["spec"]["replicas"] == 1
        assert item["spec"]["strategy"] == {"type": "Recreate"}
        assert item["spec"]["template"]["spec"]["nodeSelector"] == {
            "kubernetes.io/hostname": "socrat-5"
        }
    web = object_named(objects, "Deployment", "tavrik")["spec"]["template"]["spec"]
    database = object_named(objects, "Deployment", "tavrik-database")["spec"]["template"]["spec"]
    for pod, container, expected in [
        (web, web["initContainers"][0], {"/app/runtime": "tavrik-runtime"}),
        (
            web,
            next(item for item in web["containers"] if item["name"] == "backend"),
            {"/app/runtime": "tavrik-runtime", "/app/storage/photos": "tavrik-photos"},
        ),
        (database, database["containers"][0], {"/var/lib/mysql": "tavrik-database"}),
    ]:
        volumes = {volume["name"]: volume for volume in pod["volumes"]}
        mounts = {mount["mountPath"]: mount for mount in container["volumeMounts"]}
        for path, claim_name in expected.items():
            assert volumes[mounts[path]["name"]]["persistentVolumeClaim"]["claimName"] == claim_name
            assert not mounts[path].get("readOnly", False)
    backend = next(item for item in web["containers"] if item["name"] == "backend")
    assert (
        next(item["value"] for item in backend["env"] if item["name"] == "PHOTO_STORAGE_ROOT")
        == "/app/storage/photos"
    )


def test_images_match_both_paired_release_values_and_existing_build() -> None:
    defaults = yaml.safe_load((CHART / "values.yaml").read_text())
    release = yaml.safe_load(RELEASE.read_text())
    for path in [("image",), ("frontend", "image"), ("database", "image")]:
        left, right = defaults, release
        for key in path:
            left, right = left[key], right[key]
        assert left == right
    objects = render()
    web = object_named(objects, "Deployment", "tavrik")["spec"]["template"]["spec"]
    images = {container["name"]: container["image"] for container in web["containers"]}
    assert images == {
        "backend": (
            "harbor.socrat.alchemmist.xyz/tavrik/backend@"
            "sha256:1fa096be1b6447dd2832c800e25c223f28f33bcafae39344f106873762f90368"
        ),
        "frontend": (
            "harbor.socrat.alchemmist.xyz/tavrik/frontend@"
            "sha256:98b67c7b1d7999aadbcc5364e122615b2489ab737c90527ee96388ba35f24cc6"
        ),
    }
    assert web["imagePullSecrets"] == [{"name": "tavrik-harbor-pull"}]
    assert web["initContainers"][0]["image"] == images["backend"]
    fallback = object_named(
        render("image.digest=", "frontend.image.digest="), "Deployment", "tavrik"
    )
    for container in fallback["spec"]["template"]["spec"]["containers"]:
        assert container["image"].endswith(":cb9b4ca393cada97a2e54f9b9b79ad1c68491be4")


def test_migration_gates_web_and_secrets_do_not_cross_boundaries() -> None:
    objects = render()
    assert not any(
        obj["kind"] in {"Secret", "ClusterRole", "ClusterRoleBinding"} for obj in objects
    )
    web = object_named(objects, "Deployment", "tavrik")["spec"]["template"]["spec"]
    (migration,) = web["initContainers"]
    command = " ".join(migration.get("command", []) + migration.get("args", []))
    assert "php yii migrate --interactive=0" in command
    assert "|| true" not in command
    migration_env = {entry["name"]: entry for entry in migration["env"]}
    for name, key in [
        ("DB_NAME", "database"),
        ("DB_USER", "username"),
        ("DB_PASSWORD", "password"),
    ]:
        assert migration_env[name]["valueFrom"]["secretKeyRef"] == {
            "name": "tavrik-db",
            "key": key,
        }
    assert "tavrik-database" in migration_env["DB_DSN"]["value"]
    for container in [migration, *web["containers"]]:
        refs = [
            entry["valueFrom"]["secretKeyRef"]
            for entry in container.get("env", [])
            if "valueFrom" in entry
        ]
        assert all(ref["key"] != "root-password" for ref in refs)
        if container["name"] != "backend":
            assert all(ref["name"] != "tavrik-app" for ref in refs)
        if container["name"] == "frontend":
            assert not refs
    for obj in (item for item in objects if item["kind"] == "Deployment"):
        pod = obj["spec"]["template"]["spec"]
        assert not any("secret" in volume or "projected" in volume for volume in pod["volumes"])
        for container in pod.get("initContainers", []) + pod["containers"]:
            assert not container.get("envFrom"), (
                "all secret delivery must be explicit key references"
            )
    db = object_named(objects, "Deployment", "tavrik-database")["spec"]["template"]["spec"]
    root = next(
        entry for entry in db["containers"][0]["env"] if entry["name"] == "MARIADB_ROOT_PASSWORD"
    )
    assert root["valueFrom"]["secretKeyRef"] == {
        "name": "tavrik-db",
        "key": "root-password",
    }


def test_workloads_are_nonroot_and_keep_failures_observable() -> None:
    for deployment in (obj for obj in render() if obj["kind"] == "Deployment"):
        pod = deployment["spec"]["template"]["spec"]
        assert pod["automountServiceAccountToken"] is False
        assert pod.get("hostNetwork", False) is False
        assert pod.get("hostPID", False) is False
        assert pod["securityContext"]["runAsNonRoot"] is True
        assert pod["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault"
        identity = 999 if deployment["metadata"]["name"] == "tavrik-database" else 10001
        assert pod["securityContext"]["runAsUser"] == identity
        assert pod["securityContext"]["runAsGroup"] == identity
        assert pod["securityContext"]["fsGroup"] == identity
        assert all("hostPath" not in volume for volume in pod["volumes"])
        for container in [*pod.get("initContainers", []), *pod["containers"]]:
            security = container["securityContext"]
            assert security["readOnlyRootFilesystem"] is True
            assert security["allowPrivilegeEscalation"] is False
            assert security["capabilities"] == {"drop": ["ALL"]}
            assert security.get("runAsUser", identity) == identity
            assert security.get("runAsGroup", identity) == identity
            assert container["resources"]["requests"]["cpu"]
            assert container["resources"]["limits"]["cpu"]
            assert container["resources"]["requests"]["memory"]
            assert container["resources"]["limits"]["memory"]
        for container in pod["containers"]:
            assert container["readinessProbe"]
            assert container["livenessProbe"]
            assert "health/ready" not in json.dumps(container["livenessProbe"])
        for volume in pod["volumes"]:
            if "emptyDir" in volume:
                assert volume["emptyDir"].get("sizeLimit")


def test_internal_services_and_nginx_preserve_runtime_contract() -> None:
    objects = render()
    services = [item for item in objects if item["kind"] == "Service"]
    assert {item["metadata"]["name"] for item in services} == {
        "tavrik",
        "tavrik-database",
    }
    for service in services:
        assert not service["spec"].get("externalIPs")
        assert not service["spec"].get("loadBalancerIP")
        target = object_named(objects, "Deployment", service["metadata"]["name"])["spec"][
            "template"
        ]
        assert service["spec"]["selector"].items() <= target["metadata"]["labels"].items()
    assert not any(obj["kind"] == "Ingress" for obj in objects)
    web_service = object_named(objects, "Service", "tavrik")
    assert web_service["spec"].get("type", "ClusterIP") == "ClusterIP"
    assert [port["targetPort"] for port in web_service["spec"]["ports"]] == ["http"]
    db_service = object_named(objects, "Service", "tavrik-database")
    assert db_service["spec"].get("type", "ClusterIP") == "ClusterIP"
    policies = [obj for obj in objects if obj["kind"] == "NetworkPolicy"]
    assert len(policies) == NETWORK_POLICY_COUNT
    db_policy = next(
        obj
        for obj in policies
        if obj["spec"]["podSelector"]["matchLabels"].get("app.kubernetes.io/component")
        == "database"
    )
    assert db_policy["spec"]["ingress"][0]["ports"] == [{"protocol": "TCP", "port": 3306}]
    assert db_policy["spec"]["ingress"][0]["from"] == [
        {
            "podSelector": {
                "matchLabels": {
                    "app.kubernetes.io/instance": "tavrik",
                    "app.kubernetes.io/component": "web",
                }
            }
        }
    ]
    assert len(db_policy["spec"]["ingress"]) == 1
    assert db_policy["spec"]["policyTypes"] == ["Ingress"]
    for policy in policies:
        component = policy["spec"]["podSelector"]["matchLabels"]["app.kubernetes.io/component"]
        name = "tavrik-database" if component == "database" else "tavrik"
        labels = object_named(objects, "Deployment", name)["spec"]["template"]["metadata"]["labels"]
        assert policy["spec"]["podSelector"]["matchLabels"].items() <= labels.items()
    web_labels = object_named(objects, "Deployment", "tavrik")["spec"]["template"]["metadata"][
        "labels"
    ]
    assert (
        db_policy["spec"]["ingress"][0]["from"][0]["podSelector"]["matchLabels"].items()
        <= web_labels.items()
    )
    config = object_named(objects, "ConfigMap", "tavrik-runtime")["data"]
    assert "listen = 127.0.0.1:9000" in config["fpm.conf"]
    nginx = config["nginx.conf"]
    for fragment in [
        "listen 8080",
        "fastcgi_pass 127.0.0.1:9000",
        "client_max_body_size 210m",
        "fastcgi_param HTTPS on",
        "fastcgi_param HTTP_X_FORWARDED_PROTO https",
        "X-Frame-Options DENY",
        "X-Frame-Options SAMEORIGIN",
        "X-Content-Type-Options nosniff",
        "Referrer-Policy no-referrer",
    ]:
        assert fragment in nginx
    assert "$request_uri" not in nginx.split("log_format", 1)[1].split(";", 1)[0]
    assert "session.save_path=/app/runtime/sessions" in config["sessions.ini"]


def test_https_route_requires_exact_explicit_host() -> None:
    objects = render("ingress.enabled=true", "publicWebHost=tavrik.antropophag.ru")
    ingress = object_named(objects, "Ingress", "tavrik")
    assert ingress["metadata"]["labels"]["homelab.alchemmist.xyz/public-web"] == "true"
    assert ingress["spec"]["tls"] == [
        {"hosts": ["tavrik.antropophag.ru"], "secretName": "tavrik-tls"}
    ]
    assert ingress["spec"]["rules"][0]["host"] == "tavrik.antropophag.ru"


@pytest.mark.parametrize(
    "override",
    [
        "appSecretName=",
        "database.secretName=",
        "imagePullSecrets[0]=",
        "replicaCount=2",
        "storage.className=local-path",
        "nodeName=socrat-0",
        "resources=null",
        "resources.backend=null",
        "app=null",
        "ingress.enabled=true",
        "ingress.enabled=true,publicWebHost=other.example",
        "ingress.enabled=true,ingress.host=other.example,publicWebHost=other.example",
    ],
)
def test_invalid_or_unapproved_configuration_is_rejected(override: str) -> None:
    render()
    with pytest.raises(subprocess.CalledProcessError) as failure:
        render(override)
    assert "schema" in failure.value.stderr


def test_application_is_registered_without_activating_or_pruning() -> None:
    app = yaml.safe_load((ROOT / "deploy/argocd/apps/tavrik.yaml").read_text())
    assert "finalizers" not in app["metadata"]
    assert app["spec"]["project"] == "default"
    assert app["spec"]["source"]["path"] == "charts/tavrik"
    assert app["spec"]["source"]["targetRevision"] == "main"
    assert app["spec"]["source"]["helm"] == {
        "releaseName": "tavrik",
        "valueFiles": ["../../deploy/tavrik/values.yaml"],
        "parameters": [],
    }
    assert app["spec"]["syncPolicy"]["automated"] == {
        "enabled": False,
        "prune": False,
        "selfHeal": True,
    }
    assert app["spec"]["destination"]["namespace"] == "tavrik"
    audit = json.loads((ROOT / "deploy/mcp/service-audit.json").read_text())
    record = next(entry for entry in audit["applications"] if entry["application"] == "tavrik")
    assert record["decision"] == "own-app-no-new-wrapper"
    assert record["reason"]
