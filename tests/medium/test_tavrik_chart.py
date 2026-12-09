"""Offline acceptance contracts for Tavrik releases."""

import json
import os
import re
import stat
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
import yaml

if TYPE_CHECKING:
    from tests.tavrik_contract import Node

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts/tavrik"
RELEASE = ROOT / "deploy/tavrik/values.yaml"
NETWORK_POLICY_COUNT = 3
PROJECTED_SECRET_MODE = 0o440
PRIVATE_FILE_MODE = 0o600
PRIVATE_DIRECTORY_MODE = 0o700


def render(*overrides: str, release: bool = True) -> list["Node"]:
    """Render the public Helm interface without cluster access."""
    command = ["helm", "template", "tavrik", str(CHART), "--namespace", "tavrik"]
    if release:
        command += ["-f", str(RELEASE)]
    for override in overrides:
        command += ["--set", override]
    result = subprocess.run(
        command, capture_output=True, text=True, timeout=30, check=True
    )
    return [cast("Node", item) for item in yaml.safe_load_all(result.stdout) if item]


def object_named(objects: list["Node"], kind: str, name: str) -> "Node":
    """Find one Kubernetes object by its externally visible identity."""
    return next(
        obj
        for obj in objects
        if obj["kind"] == kind and obj["metadata"]["name"] == name
    )


@pytest.mark.parametrize("release", [False, True])
def test_persistent_data_is_explicit_retained_hdd(*, release: bool) -> None:
    objects = render(release=release)
    claims = {
        obj["metadata"]["name"]: obj
        for obj in objects
        if obj["kind"] == "PersistentVolumeClaim"
    }
    assert set(claims) == {"tavrik-photos", "tavrik-runtime"} | (
        {"tavrik-smb"} if release else set()
    )
    for name, size in [("photos", "20Gi"), ("runtime", "1Gi")]:
        claim = claims["tavrik-" + name]
        assert claim["spec"]["storageClassName"] == "local-hdd"
        assert claim["spec"]["accessModes"] == ["ReadWriteOnce"]
        assert claim["spec"]["resources"]["requests"]["storage"] == size
        annotations = claim["metadata"]["annotations"]
        assert annotations["helm.sh/resource-policy"] == "keep"
        assert "Prune=false" in annotations["argocd.argoproj.io/sync-options"]
        assert "Delete=false" in annotations["argocd.argoproj.io/sync-options"]
    for item in (obj for obj in objects if obj["kind"] in {"Deployment", "Job"}):
        if item["kind"] == "Deployment":
            assert item["spec"]["replicas"] == 1
            assert item["spec"]["strategy"] == {"type": "Recreate"}
        assert item["spec"]["template"]["spec"]["nodeSelector"] == {
            "kubernetes.io/hostname": "socrat-5"
        }
    web = object_named(objects, "Deployment", "tavrik")["spec"]["template"]["spec"]
    for pod, container, expected in [
        (
            web,
            next(item for item in web["containers"] if item["name"] == "backend"),
            {"/app/runtime": "tavrik-runtime", "/app/storage/photos": "tavrik-photos"},
        ),
    ]:
        volumes = {volume["name"]: volume for volume in pod["volumes"]}
        mounts = {mount["mountPath"]: mount for mount in container["volumeMounts"]}
        for path, claim_name in expected.items():
            assert (
                volumes[mounts[path]["name"]]["persistentVolumeClaim"]["claimName"]
                == claim_name
            )
            assert not mounts[path].get("readOnly", False)
    backend = next(item for item in web["containers"] if item["name"] == "backend")
    assert (
        next(
            item["value"]
            for item in backend["env"]
            if item["name"] == "PHOTO_STORAGE_ROOT"
        )
        == "/app/storage/photos"
    )


def test_paired_immutable_images_and_digest_precedence() -> None:
    defaults = yaml.safe_load((CHART / "values.yaml").read_text())
    release = yaml.safe_load(RELEASE.read_text())
    for component, path in [
        ("backend", ("image",)),
        ("frontend", ("frontend", "image")),
    ]:
        left, right = defaults, release
        for key in path:
            left, right = left[key], right[key]
        assert left == right
        assert right["repository"] == f"harbor.socrat.alchemmist.xyz/tavrik/{component}"
        assert re.fullmatch(r"[a-f0-9]{40}", right["tag"])
        assert re.fullmatch(r"sha256:[a-f0-9]{64}", right["digest"])
    assert release["image"]["tag"] == release["frontend"]["image"]["tag"]
    # Distinct fixture digests prove component mapping without pinning CI to
    # the bootstrap release forever. Image existence is checked by publishing.
    objects = render(
        "vpn.enabled=false",
        "app.allowPlainLdapOverVpn=false",
        "image.digest=sha256:" + "1" * 64,
        "frontend.image.digest=sha256:" + "2" * 64,
    )
    web = object_named(objects, "Deployment", "tavrik")["spec"]["template"]["spec"]
    images = {container["name"]: container["image"] for container in web["containers"]}
    assert set(images) == {"backend", "frontend"}
    assert (
        images["backend"]
        == "harbor.socrat.alchemmist.xyz/tavrik/backend@sha256:" + "1" * 64
    )
    assert (
        images["frontend"]
        == "harbor.socrat.alchemmist.xyz/tavrik/frontend@sha256:" + "2" * 64
    )
    assert web["imagePullSecrets"] == [{"name": "tavrik-harbor-pull"}]
    migration = object_named(objects, "Job", "tavrik-migrate")["spec"]["template"][
        "spec"
    ]
    assert migration["containers"][0]["image"] == images["backend"]
    fallback = object_named(
        render(
            "vpn.enabled=false",
            "app.allowPlainLdapOverVpn=false",
            "image.digest=",
            "frontend.image.digest=",
            "image.tag=" + "a" * 40,
            "frontend.image.tag=" + "b" * 40,
        ),
        "Deployment",
        "tavrik",
    )
    tagged = {
        item["name"]: item["image"]
        for item in fallback["spec"]["template"]["spec"]["containers"]
    }
    assert (
        tagged["backend"] == "harbor.socrat.alchemmist.xyz/tavrik/backend:" + "a" * 40
    )
    assert (
        tagged["frontend"] == "harbor.socrat.alchemmist.xyz/tavrik/frontend:" + "b" * 40
    )


def test_migration_gates_web_and_secrets_do_not_cross_boundaries() -> None:
    objects = render(
        "vpn.enabled=false",
        "app.allowPlainLdapOverVpn=false",
    )
    assert not any(
        obj["kind"] in {"Secret", "ClusterRole", "ClusterRoleBinding"}
        for obj in objects
    )
    web = object_named(objects, "Deployment", "tavrik")["spec"]["template"]["spec"]
    assert not web.get("initContainers")
    job = object_named(objects, "Job", "tavrik-migrate")
    assert job["metadata"]["annotations"]["argocd.argoproj.io/hook"] == "PreSync"
    pod = job["spec"]["template"]["spec"]
    assert pod["restartPolicy"] == "Never"
    assert pod["imagePullSecrets"] == [{"name": "tavrik-harbor-pull"}]
    hook_policy = job["metadata"]["annotations"][
        "argocd.argoproj.io/hook-delete-policy"
    ]
    assert "BeforeHookCreation" in hook_policy
    assert "HookFailed" not in hook_policy
    rendered_configmaps = {
        obj["metadata"]["name"] for obj in objects if obj["kind"] == "ConfigMap"
    }
    assert not any(
        volume.get("configMap", {}).get("name") in rendered_configmaps
        for volume in pod["volumes"]
    )
    assert job["spec"]["activeDeadlineSeconds"] > 0
    assert job["spec"]["backoffLimit"] > 0
    (migration,) = pod["containers"]
    command = " ".join(migration.get("command", []) + migration.get("args", []))
    assert "php yii migrate --interactive=0" in command
    assert "|| true" not in command
    backend = next(item for item in web["containers"] if item["name"] == "backend")
    for client, owner, secret, identity in [
        (migration, pod, "tavrik-db-migration", "tavrik_migrator"),
        (backend, web, "tavrik-db", "tavrik_app"),
    ]:
        env = {entry["name"]: entry for entry in client["env"]}
        assert env["DB_USER"]["value"] == identity
        assert env["DB_PASSWORD"]["valueFrom"]["secretKeyRef"] == {
            "name": secret,
            "key": "password",
        }
        assert env["DB_DSN"]["value"] == (
            "mysql:host=mariadb-common-primary.mariadb.svc.cluster.local;port=3306;dbname=tavrik;charset=utf8mb4"
        )
        assert env["DB_SSL_CA"]["value"] == "/etc/tavrik-db-ca/ca.crt"
        mount = next(
            item
            for item in client["volumeMounts"]
            if item["mountPath"] == "/etc/tavrik-db-ca"
        )
        assert mount["readOnly"] is True
        volume = next(
            item for item in owner["volumes"] if item["name"] == mount["name"]
        )
        assert volume["configMap"]["name"] == "tavrik-db-ca"
    assert "tavrik-db-migration" not in json.dumps(web)
    assert "tavrik-app" not in json.dumps(pod)
    assert "persistentVolumeClaim" not in json.dumps(pod)
    assert "root-password" not in json.dumps(objects)
    assert not any(obj["kind"] in {"MariaDB", "StatefulSet"} for obj in objects)
    assert {
        obj["metadata"]["name"] for obj in objects if obj["kind"] == "Deployment"
    } == {"tavrik", "tavrik-smb"}
    for owner in [web, pod]:
        for container in owner["containers"]:
            assert not container.get("envFrom")


def test_application_workloads_are_nonroot_and_keep_failures_observable() -> None:
    for deployment in (
        obj
        for obj in render("vpn.enabled=false", "app.allowPlainLdapOverVpn=false")
        if obj["kind"] in {"Deployment", "Job"}
        and obj["metadata"]["name"] != "tavrik-smb"
    ):
        pod = deployment["spec"]["template"]["spec"]
        assert pod["automountServiceAccountToken"] is False
        assert pod.get("hostNetwork", False) is False
        assert pod.get("hostPID", False) is False
        assert pod["securityContext"]["runAsNonRoot"] is True
        assert pod["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault"
        identity = 10001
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
        for container in (
            pod["containers"] if deployment["kind"] == "Deployment" else []
        ):
            assert container["readinessProbe"]
            assert container["livenessProbe"]
            assert "health/ready" not in json.dumps(container["livenessProbe"])
        for volume in pod["volumes"]:
            if "emptyDir" in volume:
                assert volume["emptyDir"].get("sizeLimit")


def test_internal_services_and_nginx_preserve_runtime_contract() -> None:
    objects = render("ingress.enabled=false")
    services = [item for item in objects if item["kind"] == "Service"]
    assert {item["metadata"]["name"] for item in services} == {
        "tavrik",
        "tavrik-smb",
    }
    for service in services:
        assert not service["spec"].get("externalIPs")
        assert not service["spec"].get("loadBalancerIP")
        target = object_named(objects, "Deployment", service["metadata"]["name"])[
            "spec"
        ]["template"]
        assert (
            service["spec"]["selector"].items() <= target["metadata"]["labels"].items()
        )
    assert not any(obj["kind"] == "Ingress" for obj in objects)
    web_service = object_named(objects, "Service", "tavrik")
    assert web_service["spec"].get("type", "ClusterIP") == "ClusterIP"
    assert [port["targetPort"] for port in web_service["spec"]["ports"]] == ["http"]
    policies = [obj for obj in objects if obj["kind"] == "NetworkPolicy"]
    assert len(policies) == NETWORK_POLICY_COUNT
    assert {obj["metadata"]["name"] for obj in policies} == {
        "tavrik-web",
        "tavrik-migration-egress",
        "tavrik-smb",
    }
    policy = object_named(objects, "NetworkPolicy", "tavrik-web")
    web_labels = object_named(objects, "Deployment", "tavrik")["spec"]["template"][
        "metadata"
    ]["labels"]
    assert policy["spec"]["podSelector"]["matchLabels"].items() <= web_labels.items()
    assert policy["spec"]["ingress"][0]["ports"] == [{"protocol": "TCP", "port": 8080}]
    # The PreSync migration Job is egress-only: it must reach the shared MariaDB
    # primary on 3306 and cluster DNS, and it selects the migration pod, not web.
    migration_labels = object_named(objects, "Job", "tavrik-migrate")["spec"][
        "template"
    ]["metadata"]["labels"]
    egress = object_named(objects, "NetworkPolicy", "tavrik-migration-egress")["spec"]
    assert egress["podSelector"]["matchLabels"].items() <= migration_labels.items()
    assert egress["policyTypes"] == ["Egress"]
    assert not egress.get("ingress")
    # Assert each peer together with the ports attached to its own rule, so a
    # port moved onto the wrong destination fails instead of passing silently.
    db_peer = {
        "namespaceSelector": {
            "matchLabels": {"kubernetes.io/metadata.name": "mariadb"}
        },
        "podSelector": {
            "matchLabels": {"app.kubernetes.io/instance": "mariadb-common"}
        },
    }
    dns_peer = {
        "namespaceSelector": {
            "matchLabels": {"kubernetes.io/metadata.name": "kube-system"}
        },
        "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
    }

    def rule_for(peer: dict) -> dict:
        matches = [
            rule
            for rule in egress["egress"]
            if any(peer.items() <= peer_entry.items() for peer_entry in rule["to"])
        ]
        assert len(matches) == 1, f"expected exactly one rule for {peer}"
        return matches[0]

    assert rule_for(db_peer)["ports"] == [{"protocol": "TCP", "port": 3306}]
    assert rule_for(dns_peer)["ports"] == [
        {"protocol": "TCP", "port": 53},
        {"protocol": "UDP", "port": 53},
    ]
    assert len(egress["egress"]) == 2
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


@pytest.mark.parametrize("public_ingress", [False, True])
def test_web_ingress_allows_only_cluster_traefik(*, public_ingress: bool) -> None:
    objects = render(
        f"ingress.enabled={str(public_ingress).lower()}",
        "publicWebHost=tavrik.antropophag.ru",
    )
    assert {
        obj["metadata"]["name"] for obj in objects if obj["kind"] == "NetworkPolicy"
    } == {"tavrik-web", "tavrik-migration-egress", "tavrik-smb"}
    policy = object_named(objects, "NetworkPolicy", "tavrik-web")["spec"]
    assert policy["policyTypes"] == ["Ingress"]
    # Both selectors in one peer are ANDed; two separate peers would admit
    # arbitrary kube-system pods or matching pods in unrelated namespaces.
    assert policy["ingress"] == [
        {
            "from": [
                {
                    "namespaceSelector": {
                        "matchLabels": {"kubernetes.io/metadata.name": "kube-system"}
                    },
                    "podSelector": {
                        "matchLabels": {"app.kubernetes.io/name": "traefik"}
                    },
                }
            ],
            "ports": [{"protocol": "TCP", "port": 8080}],
        }
    ]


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
        "database.migrationSecretName=",
        "database.caConfigMapName=",
        "database.host=unapproved.example",
        "imagePullSecrets[0]=",
        "replicaCount=2",
        "storage.className=local-path",
        "nodeName=socrat-0",
        "resources=null",
        "resources.backend=null",
        "app=null",
        "ingress.enabled=true,publicWebHost=",
        "ingress.enabled=true,publicWebHost=other.example",
        "ingress.enabled=true,ingress.host=other.example,publicWebHost=other.example",
    ],
)
def test_invalid_or_unapproved_configuration_is_rejected(override: str) -> None:
    render()
    with pytest.raises(subprocess.CalledProcessError) as failure:
        render(override)
    assert "schema" in failure.value.stderr


def test_application_auto_syncs_git_without_pruning() -> None:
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
        "enabled": True,
        "prune": False,
        "selfHeal": True,
    }
    assert app["spec"]["destination"]["namespace"] == "tavrik"
    audit = json.loads((ROOT / "deploy/mcp/service-audit.json").read_text())
    record = next(
        entry for entry in audit["applications"] if entry["application"] == "tavrik"
    )
    assert record["decision"] == "own-app-no-new-wrapper"
    assert record["reason"]


def test_common_database_has_scoped_tls_users_and_retained_tenant_resources() -> None:
    documents = list(
        yaml.safe_load_all(
            (ROOT / "deploy/platform/mariadb-platform/tenants/tavrik.yaml").read_text()
        )
    )
    sql = [item for item in documents if item["kind"] != "NetworkPolicy"]
    assert sorted(item["kind"] for item in sql) == [
        "Database",
        "Grant",
        "Grant",
        "User",
        "User",
    ]
    for item in sql:
        assert item["apiVersion"] == "k8s.mariadb.com/v1alpha1"
        assert item["metadata"]["namespace"] == "mariadb"
        assert item["spec"]["mariaDbRef"] == {"name": "mariadb-common"}
        assert item["spec"]["cleanupPolicy"] == "Skip"
        assert (
            item["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]
            == "Prune=false,Delete=false"
        )
    database = next(item for item in sql if item["kind"] == "Database")
    assert database["spec"]["name"] == "tavrik"
    users = {item["spec"]["name"]: item for item in sql if item["kind"] == "User"}
    for username, secret in [
        ("tavrik_app", "tavrik-db"),
        ("tavrik_migrator", "tavrik-db-migration"),
    ]:
        assert users[username]["spec"]["require"] == {"ssl": True}
        assert users[username]["spec"]["passwordSecretKeyRef"] == {
            "name": secret,
            "key": "password",
        }
    grants = {
        item["spec"]["username"]: item["spec"]
        for item in sql
        if item["kind"] == "Grant"
    }
    for grant in grants.values():
        assert grant["database"] == "tavrik"
        assert grant["table"] == "*"
        assert grant["grantOption"] is False
    assert set(grants["tavrik_app"]["privileges"]) == {
        "SELECT",
        "INSERT",
        "UPDATE",
        "DELETE",
    }
    assert set(grants["tavrik_migrator"]["privileges"]) == {
        "SELECT",
        "INSERT",
        "UPDATE",
        "DELETE",
        "CREATE",
        "ALTER",
        "DROP",
        "INDEX",
        "REFERENCES",
    }
    assert not any(
        item["kind"] in {"Secret", "MariaDB", "Service", "StatefulSet"}
        for item in documents
    )


def test_common_database_access_requires_tavrik_namespace_and_client_labels() -> None:
    documents = list(
        yaml.safe_load_all(
            (ROOT / "deploy/platform/mariadb-platform/tenants/tavrik.yaml").read_text()
        )
    )
    (policy,) = [item for item in documents if item["kind"] == "NetworkPolicy"]
    assert policy["metadata"]["namespace"] == "mariadb"
    assert policy["spec"]["podSelector"] == {
        "matchLabels": {"app.kubernetes.io/instance": "mariadb-common"}
    }
    assert policy["spec"]["policyTypes"] == ["Ingress"]
    (rule,) = policy["spec"]["ingress"]
    assert rule["ports"] == [{"protocol": "TCP", "port": 3306}]
    (peer,) = rule["from"]
    assert peer["namespaceSelector"] == {
        "matchLabels": {"kubernetes.io/metadata.name": "tavrik"}
    }
    assert peer["podSelector"]["matchLabels"] == {
        "app.kubernetes.io/instance": "tavrik"
    }
    assert peer["podSelector"]["matchExpressions"] == [
        {
            "key": "app.kubernetes.io/component",
            "operator": "In",
            "values": ["web", "migration"],
        }
    ]
    objects = render()
    for kind, name, component in [
        ("Deployment", "tavrik", "web"),
        ("Job", "tavrik-migrate", "migration"),
    ]:
        labels = object_named(objects, kind, name)["spec"]["template"]["metadata"][
            "labels"
        ]
        assert labels["app.kubernetes.io/instance"] == "tavrik"
        assert labels["app.kubernetes.io/component"] == component


def vpn_render(*overrides: str) -> list["Node"]:
    """Exercise the public VPN chart inputs with immutable fixture versions."""
    return render(
        "vpn.enabled=true",
        "vpn.secretName=tavrik-vpn",
        "vpn.image.repository=harbor.socrat.alchemmist.xyz/tavrik/vpn",
        "vpn.image.tag=" + "c" * 40,
        "vpn.image.digest=sha256:" + "4" * 64,
        "vpn.image.pullPolicy=IfNotPresent",
        "appSecretName=tavrik-app-vpn",
        "app.allowPlainLdapOverVpn=true",
        *overrides,
    )


def test_vpn_is_a_restricted_pod_local_sidecar() -> None:
    objects = vpn_render()
    pod = object_named(objects, "Deployment", "tavrik")["spec"]["template"]["spec"]
    containers = {item["name"]: item for item in pod["containers"]}
    assert set(containers) == {"backend", "frontend", "corporate-vpn"}
    vpn = containers["corporate-vpn"]
    assert vpn["image"] == "harbor.socrat.alchemmist.xyz/tavrik/vpn@sha256:" + "4" * 64
    assert vpn["args"] == [
        "serve",
        "--config",
        "/vpn-runtime/session-root/config.json",
        "--secrets",
        "/vpn-runtime/session-root/identity",
        "--runtime",
        "/vpn-runtime/session-root",
    ]
    assert not vpn.get("ports")
    assert not vpn.get("envFrom")
    assert not vpn.get("readinessProbe")
    assert not vpn.get("livenessProbe")
    assert vpn["securityContext"]["capabilities"] == {"drop": ["ALL"]}
    assert vpn["securityContext"]["readOnlyRootFilesystem"] is True
    assert vpn["securityContext"]["allowPrivilegeEscalation"] is False
    assert pod.get("hostNetwork", False) is False
    assert pod["automountServiceAccountToken"] is False
    assert pod.get("shareProcessNamespace", False) is False
    identity = 10001
    for container in [*pod["initContainers"], vpn]:
        security = container["securityContext"]
        assert (
            security.get("runAsUser", pod["securityContext"]["runAsUser"]) == identity
        )
        assert (
            security.get("runAsGroup", pod["securityContext"]["runAsGroup"]) == identity
        )
        assert (
            security.get("runAsNonRoot", pod["securityContext"]["runAsNonRoot"]) is True
        )
        assert (
            security.get("seccompProfile", pod["securityContext"]["seccompProfile"])[
                "type"
            ]
            == "RuntimeDefault"
        )
        assert security["readOnlyRootFilesystem"] is True
        assert security["allowPrivilegeEscalation"] is False
        assert security["capabilities"] == {"drop": ["ALL"]}
        for boundary in ("requests", "limits"):
            assert container["resources"][boundary]["cpu"]
            assert container["resources"][boundary]["memory"]
    assert {m["name"] for m in vpn["volumeMounts"]} == {"vpn-runtime", "vpn-tmp"}
    service = object_named(objects, "Service", "tavrik")
    assert service["spec"]["ports"] == [
        {"name": "http", "port": 80, "targetPort": "http"}
    ]


def test_vpn_identity_is_confined_to_init_and_private_memory() -> None:
    objects = vpn_render()
    pod = object_named(objects, "Deployment", "tavrik")["spec"]["template"]["spec"]
    (init,) = pod["initContainers"]
    assert init["name"] == "vpn-prepare"
    assert init["image"] == "harbor.socrat.alchemmist.xyz/tavrik/vpn@sha256:" + "4" * 64
    mounts = {m["name"]: m for m in init["volumeMounts"]}
    assert set(mounts) == {"vpn-identity", "vpn-runtime"}
    assert mounts["vpn-identity"]["readOnly"] is True
    volumes = {v["name"]: v for v in pod["volumes"]}
    assert volumes["vpn-identity"]["secret"]["secretName"] == "tavrik-vpn"
    assert volumes["vpn-identity"]["secret"]["defaultMode"] == PROJECTED_SECRET_MODE
    assert volumes["vpn-runtime"]["emptyDir"] == {
        "medium": "Memory",
        "sizeLimit": "64Mi",
    }
    assert volumes["vpn-tmp"]["emptyDir"] == {"medium": "Memory", "sizeLimit": "16Mi"}
    for container in pod["containers"]:
        assert "vpn-identity" not in {m["name"] for m in container["volumeMounts"]}
        if container["name"] in {"backend", "frontend"}:
            assert not {m["name"] for m in container["volumeMounts"]} & {
                "vpn-runtime",
                "vpn-tmp",
            }
    backend = next(c for c in pod["containers"] if c["name"] == "backend")
    env = {e["name"]: e for e in backend["env"]}
    for key in [
        "APP_SECRET",
        "LDAP_URL",
        "LDAP_UPN_SUFFIX",
        "BI_DSN",
        "BI_USER",
        "BI_PASSWORD",
    ]:
        assert env[key]["valueFrom"]["secretKeyRef"]["name"] == "tavrik-app-vpn"
    assert env["LDAP_ALLOW_PLAIN_VPN"]["value"] == "1"
    assert "tavrik-vpn" not in json.dumps(
        object_named(objects, "Job", "tavrik-migrate")
    )


def test_disabling_vpn_removes_its_containers_and_volumes() -> None:
    objects = vpn_render("vpn.enabled=false", "app.allowPlainLdapOverVpn=false")
    pod = object_named(objects, "Deployment", "tavrik")["spec"]["template"]["spec"]
    assert {c["name"] for c in pod["containers"]} == {"backend", "frontend"}
    assert not pod.get("initContainers")
    assert not any(v["name"].startswith("vpn-") for v in pod["volumes"])


@pytest.mark.parametrize(
    "override",
    [
        "vpn.secretName=",
        "vpn.image.digest=",
        "vpn.image.repository=unapproved.invalid/vpn",
        "resources.vpn=null",
        "resources.vpnInit=null",
        "app.allowPlainLdapOverVpn=false",
        "vpn.enabled=false,app.allowPlainLdapOverVpn=true",
    ],
)
def test_incomplete_enabled_vpn_configuration_is_rejected(override: str) -> None:
    with pytest.raises(subprocess.CalledProcessError) as failure:
        vpn_render(override)
    assert "schema" in failure.value.stderr


def test_vpn_init_copies_private_files_idempotently_without_resetting_attempt(
    tmp_path: Path,
) -> None:
    pod = object_named(vpn_render(), "Deployment", "tavrik")["spec"]["template"]["spec"]
    (init,) = pod["initContainers"]
    assert init["command"] == ["sh", "-ec"]
    source, runtime, binaries = (
        tmp_path / name for name in ("source", "runtime", "bin")
    )
    for directory in (source, runtime, binaries):
        directory.mkdir()
    # Model the setgid parent created by kubelet for an fsGroup emptyDir.
    runtime.chmod(stat.S_ISGID | PRIVATE_DIRECTORY_MODE)
    names = [
        "config.json",
        "username",
        "password",
        "client-cert.pem",
        "client-key.pem",
        "verified-server.pem",
    ]
    for name in [*names, "unrelated"]:
        (source / name).write_text("fixture-" + name)
    python = binaries / "python3"
    python.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$@" >> "$VPN_INIT_CALLS"\n'
        '[ "${VPN_INIT_FAIL:-0}" = 1 ] && exit 19\n'
        '[ "$1" = /opt/tavrik-vpn/client.py ] && [ "$2" = check ]\n'
    )
    python.chmod(0o755)
    script = (
        init["args"][0]
        .replace("/vpn-source", str(source))
        .replace("/vpn-runtime", str(runtime))
    )
    calls = tmp_path / "check-calls"
    environment = {
        **os.environ,
        "PATH": str(binaries) + os.pathsep + os.environ["PATH"],
        "VPN_INIT_CALLS": str(calls),
    }
    session = runtime / "session-root"
    for attempt in range(2):
        if attempt:
            (session / "auth-attempted").write_text("preserve")
            (source / "password").write_text("replacement-fixture")
        result = subprocess.run(
            ["sh", "-ec", script],
            env=environment,
            capture_output=True,
            timeout=10,
            check=False,
        )
        assert result.returncode == 0
        for name in names:
            copied = (
                session / name if name == "config.json" else session / "identity" / name
            )
            assert copied.read_bytes() == (source / name).read_bytes()
            assert stat.S_IMODE(copied.stat().st_mode) == PRIVATE_FILE_MODE
        assert stat.S_IMODE(session.stat().st_mode) == PRIVATE_DIRECTORY_MODE
        assert (
            stat.S_IMODE((session / "identity").stat().st_mode)
            == PRIVATE_DIRECTORY_MODE
        )
        assert not (session / "identity" / "unrelated").exists()
    expected_check = [
        "/opt/tavrik-vpn/client.py",
        "check",
        "--config",
        str(session / "config.json"),
        "--secrets",
        str(session / "identity"),
    ]
    assert calls.read_text().splitlines() == expected_check * 2
    failed = subprocess.run(
        ["sh", "-ec", script],
        env={**environment, "VPN_INIT_FAIL": "1"},
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert failed.returncode != 0
    assert calls.read_text().splitlines() == expected_check * 3
    assert (session / "auth-attempted").read_text() == "preserve"


@pytest.mark.parametrize("length", [1, 253])
def test_vpn_secret_name_length_boundary_is_accepted(length: int) -> None:
    objects = vpn_render("vpn.secretName=" + "a" * length)
    pod = object_named(objects, "Deployment", "tavrik")["spec"]["template"]["spec"]
    volume = next(v for v in pod["volumes"] if v["name"] == "vpn-identity")
    assert volume["secret"]["secretName"] == "a" * length


def test_vpn_secret_name_over_limit_is_rejected() -> None:
    with pytest.raises(subprocess.CalledProcessError) as failure:
        vpn_render("vpn.secretName=" + "a" * 254)
    assert "schema" in failure.value.stderr
