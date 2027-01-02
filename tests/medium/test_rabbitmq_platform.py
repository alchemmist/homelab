"""Exercise the staged messaging catalog without credentials or network access."""

import hashlib
import json
import runpy
import subprocess
from pathlib import Path

import pytest
import yaml

from ci.quality.closed_root_backend import entries, plain, view
from tests.support.amqp_tls import ca_pem

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "deploy/platform/rabbitmq-platform/messaging-access.yaml"


def without_reference_tags(data: str) -> str:
    """Remove only Authentik reference tokens, preserving quoted and block scalars."""
    tags = [token for token in yaml.scan(data) if isinstance(token, yaml.tokens.TagToken)]
    for tag in reversed(tags):
        if tag.value in (("!", "Find"), ("!", "KeyOf")):
            data = data[: tag.start_mark.index] + data[tag.end_mark.index :]
    return data


def test_blueprint_reference_tokens_preserve_literals() -> None:
    """Only actual YAML tags should disappear before safe loading."""
    data = "ref: !KeyOf app\nname: '!Find literal'\nexpression: |\n  !KeyOf literal\n"
    assert yaml.safe_load(without_reference_tags(data)) == {
        "ref": "app",
        "name": "!Find literal",
        "expression": "!KeyOf literal\n",
    }


def field(item: object, *path: str | int) -> object:
    """Follow a manifest path while validating each container type."""
    for key in path:
        item = entries(item)[key] if isinstance(key, int) else view(item)[key]
    return item


def render(*args: str, reject: str = "") -> dict[tuple[str, str], dict[str, object]]:
    """Use the production catalog and optionally override the next rollout gate."""
    app = yaml.safe_load((ROOT / "deploy/argocd/apps/rabbitmq-platform.yaml").read_text())
    source = app["spec"]["source"]
    chart = ROOT / source["path"]
    values = [(chart / value).resolve() for value in source["helm"]["valueFiles"]]
    assert values == [CATALOG]
    result = subprocess.run(
        [
            "helm",
            "template",
            "rabbitmq-platform",
            str(chart),
            "-n",
            "rabbitmq",
            "-f",
            str(values[0]),
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if reject:
        assert result.returncode != 0
        assert "failed parsing" not in result.stderr.lower()
        assert "schema" in result.stderr or "execution error" in result.stderr
        assert reject in result.stderr, result.stderr
        return {}
    assert result.returncode == 0, result.stderr
    docs = [x for x in yaml.safe_load_all(result.stdout) if x]
    resources = {(x["kind"], x["metadata"]["name"]): x for x in docs}
    assert len(resources) == len(docs)
    return resources


def test_trust_bootstrap_needs_no_topology_webhook() -> None:
    """Avoid a TLS readiness dependency cycle with the topology controller."""
    initial = render("--set", "stage=trust")
    assert not any(plain(x["apiVersion"]).startswith("rabbitmq.com/") for x in initial.values())
    ca = initial["Certificate", "rabbitmq-ca"]
    assert field(ca, "spec", "privateKey", "rotationPolicy") == "Never"
    assert field(initial["ConfigMap", "rabbitmq-scripts"], "data", "overlap.pem") == ""
    job = initial["CronJob", "deliver-socrat-rabbitmq-ca"]
    pod = field(job, "spec", "jobTemplate", "spec", "template", "spec")
    source = field(pod, "volumes", 1, "projected", "sources")
    assert source == [
        {
            "secret": {
                "name": "rabbitmq-ca",
                "items": [{"key": "tls.crt", "path": "ca.crt"}],
            }
        }
    ]
    common = render("--set", "stage=common,tiers.common.ui=false,tiers.common.publicUI=false")
    assert ("RabbitmqCluster", "rabbitmq-common") in common
    assert ("RabbitmqCluster", "rabbitmq-critical") not in common
    assert not any(kind == "IngressRoute" for kind, _ in common)


def test_tiers_and_runtime_rights() -> None:
    """Only platform-owned topology may be configured; writes use verified AMQP."""
    resources = render("--set", "stage=both,tiers.common.ui=false,tiers.common.publicUI=false")
    assert resources["StorageClass", "rabbitmq-local-retain"]["reclaimPolicy"] == "Retain"
    for tier, replicas, queue in [("common", 1, "classic"), ("critical", 3, "quorum")]:
        cluster = "rabbitmq-" + tier
        user = "probe-" + tier
        spec = view(resources["RabbitmqCluster", cluster]["spec"])
        assert spec["replicas"] == replicas
        ca = plain(field(spec, "tls", "caSecretName"))
        assert field(resources["Secret", ca], "metadata", "namespace") == "rabbitmq"
        assert ca == "socrat-rabbitmq-broker-ca"
        dns = entries(field(resources["Certificate", cluster], "spec", "dnsNames"))
        assert f"*.{cluster}-nodes.rabbitmq.svc" in dns
        assert f"*.{cluster}-nodes.rabbitmq.svc.cluster.local" in dns
        assert view(spec["tls"])["disableNonTLSListeners"] is True
        assert view(spec["persistence"])["storageClassName"] == "rabbitmq-local-retain"
        assert view(resources["Vhost", user]["spec"])["defaultQueueType"] == queue
        for suffix in ("-work", "-dead"):
            q = view(resources["Queue", user + suffix]["spec"])
            assert q["type"] == queue and q["durable"] and q["deletionPolicy"] == "retain"
        assert field(resources["Binding", user + "-work"], "spec", "source") == "events"
        assert field(resources["Binding", user + "-dead"], "spec", "source") == "failures"
        assert (
            field(resources["Policy", user], "spec", "definition", "dead-letter-exchange")
            == "failures"
        )
        assert view(resources["Permission", user]["spec"])["permissions"] == {
            "configure": "^$",
            "read": "^work$",
            "write": "^events$",
        }
        assert (
            view(view(resources["Policy", user]["spec"])["definition"])["dead-letter-routing-key"]
            == "dead"
        )
        assert (
            view(view(resources["OperatorPolicy", user]["spec"])["definition"])["overflow"]
            == "reject-publish"
        )
        assert (
            field(resources["Policy", user], "spec", "definition", "overflow") == "reject-publish"
        )
        policy = view(resources["NetworkPolicy", "amqp-" + user]["spec"])
        assert view(entries(policy["ingress"])[0])["ports"] == [{"port": 5671}]
        assert view(view(policy["podSelector"])["matchLabels"])["app.kubernetes.io/name"] == cluster
    assert view(resources["PodDisruptionBudget", "rabbitmq-critical"]["spec"])["minAvailable"] == 2
    assert (
        view(view(resources["Policy", "probe-critical"]["spec"])["definition"])["delivery-limit"]
        == 5
    )
    rules = field(resources["PrometheusRule", "socrat-rabbitmq"], "spec", "groups", 0, "rules")
    jobs = {name for kind, name in resources if kind == "CronJob"}
    assert len(entries(rules)) == 29 + len(jobs)
    for rule in entries(rules):
        tier_label = plain(field(rule, "labels", "rabbitmq_tier"))
        if field(rule, "alert") == "RabbitMQDeliveryStale":
            job = plain(field(rule, "labels", "cronjob"))
            jobs.remove(job)
            schedule = field(resources["CronJob", job], "spec")
            assert field(schedule, "schedule") == "*/5 * * * *"
            assert field(schedule, "startingDeadlineSeconds") == 240
            assert field(schedule, "concurrencyPolicy") == "Forbid"
            metric = (
                f'kube_cronjob_status_last_successful_time{{namespace="rabbitmq",cronjob="{job}"}}'
            )
            expr = plain(field(rule, "expr"))
            assert f"absent({metric})" in expr and expr.count(metric) == 2
            assert "> 600" in expr and field(rule, "for") == "10m"
            continue
        if tier_label == "shared":
            assert field(rule, "labels", "certificate") == "rabbitmq-ca"
            continue
        assert tier_label in ("common", "critical")
        assert tier_label in plain(field(rule, "expr"))
        if field(rule, "alert") == "RabbitMQQuorumLost":
            assert tier_label == "critical"
    assert not jobs
    for title in ("overview", "applications", "queues"):
        dashboard = view(resources["ConfigMap", "socrat-rabbitmq-" + title]["data"])
        assert json.loads(plain(next(iter(dashboard.values()))))["panels"]


def test_consumer_and_opt_in_ui() -> None:
    """Cross-namespace delivery is a single-Secret patch, never a secret reader."""
    resources = render(
        "--set",
        "stage=both,tiers.common.ui=true,tiers.common.publicUI=false,privateCIDRs[0]=10.10.0.0/24",
        "--set",
        "tenants[2].name=demo,tenants[2].namespace=example,tenants[2].app=worker,tenants[2].tier=common,tenants[2].queues=4,tenants[2].connections=5",
    )
    monitor = view(resources["Permission", "observe-demo"]["spec"])
    assert monitor["vhost"] == "demo"
    assert monitor["userReference"] == {"name": "monitor-common"}
    assert monitor["permissions"] == dict.fromkeys(("configure", "write", "read"), "^$")
    owner = resources["ConfigMap", "rabbitmq-owner-demo"]
    assert owner["immutable"] is True
    assert owner["data"] == {"namespace": "example", "tier": "common"}
    assert field(owner, "metadata", "annotations", "argocd.argoproj.io/sync-wave") == "-2"
    role = resources["Role", "deliver-socrat-rabbitmq-demo"]
    assert view(role["metadata"])["namespace"] == "example"
    assert role["rules"] == [
        {
            "apiGroups": [""],
            "resources": ["secrets"],
            "resourceNames": ["socrat-rabbitmq-demo"],
            "verbs": ["patch"],
        }
    ]
    assert "data" not in resources["Secret", "socrat-rabbitmq-demo"]
    route = field(resources["IngressRoute", "rabbitmq-common"], "spec", "routes", 0)
    assert field(route, "middlewares") == [{"name": "rabbitmq-common-private"}]
    middleware = plain(field(route, "middlewares", 0, "name"))
    sources = field(resources["Middleware", middleware], "spec", "ipAllowList", "sourceRange")
    assert sources == ["10.10.0.0/24"]
    assert field(route, "services", 0, "scheme") == "https"
    transport = plain(field(route, "services", 0, "serversTransport"))
    sni = field(resources["ServersTransport", transport], "spec", "serverName")
    assert sni == "rabbitmq-common.rabbitmq.svc.cluster.local"
    assert sni in entries(field(resources["Certificate", "rabbitmq-common"], "spec", "dnsNames"))
    assert ("IngressRoute", "rabbitmq-critical") not in resources
    data = plain(
        view(resources["ConfigMap", "authentik-rabbitmq-common"]["data"])["rabbitmq-common.yaml"]
    )
    blueprint = yaml.safe_load(without_reference_tags(data))
    assert any(e.get("id") == "developers-demo" for e in blueprint["entries"])
    assert "read:demo/diagnostic-*" in data
    rules = field(resources["PrometheusRule", "socrat-rabbitmq"], "spec", "groups", 0, "rules")
    missing = [
        plain(field(r, "expr"))
        for r in entries(rules)
        if field(r, "alert") == "RabbitMQCertificateMetricsMissing"
    ]
    assert len(missing) == 4
    for cert in (
        "rabbitmq-ca",
        "rabbitmq-common",
        "rabbitmq-common-ui",
        "rabbitmq-critical",
    ):
        assert any(f'name="{cert}"' in expr for expr in missing)
    assert not any("rabbitmq-critical-ui" in expr for expr in missing)


@pytest.mark.parametrize(
    ("bad", "diagnostic"),
    [
        ("tiers.critical.nodes[1]=socrat-2", "socrat-5"),
        ("tiers.critical.nodes[1]=socrat-0", "are equal"),
        ("tiers.common.storage=nfs-shared", "rabbitmq-local-retain"),
        ("tiers.common.ui=true", "private operator CIDRs required"),
        ("tiers.common.ui=true,privateCIDRs[0]=0.0.0.0/0", "pattern"),
        (
            "tiers.common.ui=true,privateCIDRs[0]=10.10.0.0/24,privateCIDRs[1]=10.999.0.1/24",
            "pattern",
        ),
        ("tiers.common.ui=true,privateCIDRs[0]=10.0.1/24", "pattern"),
        ("tiers.common.ui=true,privateCIDRs[0]=192.168.0.1/33", "pattern"),
        ("tenants[1].name=probe-common", "duplicate tenant or missing broker tier"),
        ("tenants[0].namespace=foreign", "reserved probe identity"),
        ("tenants[1].queues=1", "minimum"),
    ],
)
def test_reject_unsafe_catalog(bad: str, diagnostic: str) -> None:
    """Require a schema or template diagnostic, not just a failed Helm invocation."""
    render(
        "--set",
        "stage=both,tiers.common.ui=false,tiers.common.publicUI=false",
        "--set",
        bad,
        reject=diagnostic,
    )


def test_critical_placement_matches_storage() -> None:
    """Require one critical pod per eligible hostname, not a zone assumption."""
    resources = render("--set", "stage=both,tiers.common.ui=false,tiers.common.publicUI=false")
    storage = resources["StorageClass", "rabbitmq-local-retain"]
    nodes = field(storage, "allowedTopologies", 0, "matchLabelExpressions", 0, "values")
    assert nodes == ["socrat-0", "socrat-1", "socrat-5"]
    affinity = field(resources["RabbitmqCluster", "rabbitmq-critical"], "spec", "affinity")
    required = "requiredDuringSchedulingIgnoredDuringExecution"
    placement = field(
        affinity,
        "nodeAffinity",
        required,
        "nodeSelectorTerms",
        0,
        "matchExpressions",
        0,
    )
    assert placement == {
        "key": "kubernetes.io/hostname",
        "operator": "In",
        "values": nodes,
    }
    spread = field(affinity, "podAntiAffinity", required, 0)
    assert field(spread, "topologyKey") == "kubernetes.io/hostname"
    assert field(spread, "labelSelector", "matchLabels") == {
        "app.kubernetes.io/name": "rabbitmq-critical"
    }


def test_delivery_namespace_is_a_string() -> None:
    """Preserve a valid namespace even when YAML would coerce its name."""
    resources = render(
        "--set",
        "stage=common,tenants[2].name=demo,tenants[2].tier=common,tenants[2].app=worker,tenants[2].queues=2,tenants[2].connections=3",
        "--set-string",
        "tenants[2].namespace=true",
    )
    for kind in ("Secret", "Role", "RoleBinding"):
        name = "socrat-rabbitmq-demo" if kind == "Secret" else "deliver-socrat-rabbitmq-demo"
        assert field(resources[kind, name], "metadata", "namespace") == "true"


def test_catalog_and_collector_enable_only_common() -> None:
    """Keep the reviewed promotion stage aligned with the sole scrape pipeline."""
    resources = render()
    observed = {name for kind, name in resources if kind == "RabbitmqCluster"}
    assert observed == {"rabbitmq-common"}
    assert {name for kind, name in resources if kind == "IngressRoute"} == observed
    values = yaml.safe_load((ROOT / "charts/prometheus/values.yaml").read_text())
    assert values["rabbitmqTiers"] == ["common"]
    assert ("Service", "rabbitmq-common-metrics") in resources
    assert ("Service", "rabbitmq-critical-metrics") not in resources


def test_stage_common_identity_without_opening_management() -> None:
    """The first promotion adds only an unmounted blueprint, never a live route."""
    disabled = "tiers.common.ui=false,tiers.common.publicUI=false"
    staged = render("--set", disabled)
    blueprint = staged.pop(("ConfigMap", "authentik-rabbitmq-common"))
    assert field(blueprint, "metadata", "namespace") == "identity"
    assert staged == render("--set", disabled + ",tiers.common.stageIdentity=false")
    assert ("IngressRoute", "rabbitmq-common") not in staged
    assert ("ConfigMap", "authentik-rabbitmq-critical") not in staged
    assert ("ConfigMap", "authentik-rabbitmq-common") not in render("--set", "stage=trust")


def test_catalog_opens_only_common_after_certificate() -> None:
    """The merged catalog must not expose Critical or enable a password route."""
    resources = render()
    name = "rabbitmq-common"
    assert [n for kind, n in resources if kind == "IngressRoute"] == [name]
    assert ("RabbitmqCluster", "rabbitmq-critical") not in resources
    assert ("ConfigMap", "authentik-rabbitmq-critical") not in resources
    cert = resources["Certificate", name + "-ui"]
    route = resources["IngressRoute", name]
    wave = "argocd.argoproj.io/sync-wave"
    assert field(cert, "metadata", "annotations", wave) == "-2"
    for key in (
        ("RabbitmqCluster", name),
        ("Middleware", name + "-bootstrap"),
        ("ServersTransport", name),
    ):
        metadata = view(resources[key]["metadata"])
        assert view(metadata.get("annotations", {})).get(wave, "0") == "0"
    assert field(route, "metadata", "annotations", wave) == "2"
    assert field(cert, "spec", "issuerRef", "name") == "letsencrypt-http01"
    assert field(route, "spec", "tls", "secretName") == field(cert, "spec", "secretName")
    shell, api = entries(field(route, "spec", "routes"))
    assert field(shell, "middlewares") == [{"name": name + "-bootstrap"}]
    assert "HeaderRegexp(`Authorization`, `^Bearer " in plain(field(api, "match"))
    settings = plain(
        field(resources["RabbitmqCluster", name], "spec", "rabbitmq", "additionalConfig")
    )
    issuer = f"https://auth.socrat.alchemmist.xyz/application/o/{name}/"
    assert "management.oauth_enabled = true\n" in settings
    assert "management.oauth_disable_basic_auth = true\n" in settings
    assert "!Path(`/api/login`)" in plain(field(api, "match"))
    assert f"auth_oauth2.issuer = {issuer}\n" in settings
    assert f"auth_oauth2.jwks_uri = {issuer}jwks/" in settings
    assert f"management.oauth_metadata_url = {issuer}.well-known/openid-configuration" in settings


def test_official_ui_hosts_match_exact_authentik_callbacks() -> None:
    """Bind each tier to one host across TLS, routing and OIDC."""
    resources = render(
        "--set",
        "stage=both,tiers.common.ui=true,tiers.critical.ui=true,tiers.common.publicUI=false,privateCIDRs[0]=10.10.0.0/24",
    )
    for tier in ("common", "critical"):
        name = f"rabbitmq-{tier}"
        host = f"rabbitmq.{tier}.socrat.alchemmist.xyz"
        route = resources["IngressRoute", name]
        assert field(route, "spec", "routes", 0, "match") == f"Host(`{host}`)"
        assert field(resources["Certificate", name + "-ui"], "spec", "dnsNames") == [host]
        config = resources["ConfigMap", "authentik-" + name]
        data = plain(field(config, "data", name + ".yaml"))
        assert f"meta_launch_url: https://{host}/" in data
        blueprint = yaml.safe_load(without_reference_tags(data))
        (provider,) = [entry for entry in blueprint["entries"] if entry.get("id") == "provider"]
        redirects = provider["attrs"]["redirect_uris"]
        assert sorted(redirects, key=lambda item: item["redirect_uri_type"]) == [
            {
                "matching_mode": "strict",
                "redirect_uri_type": kind,
                "url": f"https://{host}{path}",
            }
            for path, kind in (
                ("/js/oidc-oauth/login-callback.html", "authorization"),
                ("/", "logout"),
            )
        ]
        broker = resources["RabbitmqCluster", name]
        assert field(broker, "spec", "image") == "rabbitmq:4.4.2-management", (
            "Recheck oidc_settings_from login and logout URIs before upgrading the broker"
        )
        settings = plain(field(broker, "spec", "rabbitmq", "additionalConfig"))
        assert "management.oauth_disable_basic_auth = true" in settings
        assert f"management.oauth_client_id = {name}" in settings


@pytest.mark.parametrize("tier", ["common", "critical"])
def test_public_management_requires_bearer_api(tier: str) -> None:
    """Allow browser bootstrap, not the broker password login or a bare host route."""
    flags = f"stage=both,tiers.{tier}.ui=true,tiers.{tier}.publicUI=true"
    render("--set", flags + ",privateCIDRs[0]=10.10.0.0/24", reject="public UI cannot")
    resources = render("--set", flags)
    name = f"rabbitmq-{tier}"
    route = resources["IngressRoute", name]
    assert field(route, "spec", "entryPoints") == ["websecure"]
    shell, api = entries(field(route, "spec", "routes"))
    for rule in (shell, api):
        assert plain(field(rule, "match")).startswith(
            f"Host(`rabbitmq.{tier}.socrat.alchemmist.xyz`) &&"
        )
        assert field(rule, "services") == [
            {"name": name, "port": 15671, "scheme": "https", "serversTransport": name}
        ]
    bootstrap = plain(field(shell, "match"))
    assert "Method(`GET`)" in bootstrap
    assert "Path(`/api/version`)" in bootstrap
    assert bootstrap.count("/api/") == 1
    assert "PathPrefix(`/api/`)" not in bootstrap
    assert field(shell, "middlewares") == [{"name": name + "-bootstrap"}]
    strip = resources["Middleware", name + "-bootstrap"]
    assert field(strip, "spec", "headers", "customRequestHeaders", "Authorization") == ""
    match = plain(field(api, "match"))
    assert "PathPrefix(`/api/`) && !Path(`/api/login`)" in match
    assert "HeaderRegexp(`Authorization`, `^Bearer " in match


def test_authentik_mounts_only_staged_common_blueprint() -> None:
    """Keep the worker dependency satisfiable without activating Critical or managing users."""
    identity = yaml.safe_load((ROOT / "deploy/platform/authentik/values.yaml").read_text())
    assert not any(
        m.startswith("authentik-rabbitmq-") for m in identity["blueprints"]["configMaps"]
    )
    worker = identity["worker"]
    name = "authentik-rabbitmq-common"
    volume = "blueprints-cm-" + name
    assert [v for v in worker["volumes"] if "rabbitmq" in v["name"]] == [
        {"name": volume, "configMap": {"name": name, "optional": True}}
    ]
    assert [v for v in worker["volumeMounts"] if "rabbitmq" in v["name"]] == [
        {
            "name": volume,
            "mountPath": "/blueprints/mounted/cm-" + name,
            "readOnly": True,
        }
    ]
    config = render()["ConfigMap", "authentik-rabbitmq-common"]
    data = plain(field(config, "data", "rabbitmq-common.yaml"))
    blueprint = yaml.safe_load(without_reference_tags(data))
    groups = [e for e in blueprint["entries"] if e["model"] == "authentik_core.group"]
    assert {g["identifiers"]["name"] for g in groups} == {
        "rabbitmq-common-administrators",
        "rabbitmq-common-monitors",
        "rabbitmq-common-developers-spi-triage",
        "rabbitmq-common-developers-wishlist",
        "rabbitmq-common-developers-authwall",
        "rabbitmq-common-developers-blog-updates-worker",
        "rabbitmq-common-developers-wiki-openapi-worker",
    }
    assert all(g["attrs"] == {"is_superuser": False} for g in groups)
    assert not any(e["model"] == "authentik_core.user" for e in blueprint["entries"])


@pytest.mark.parametrize("tier", ["common", "critical"])
def test_owner_admission_and_administrator_scopes(tier: str) -> None:
    """Use the existing owner group in both IAM layers without provisioning identities."""
    resources = render("--set", "stage=both,tiers.critical.stageIdentity=true")
    name = f"rabbitmq-{tier}"
    config = resources["ConfigMap", "authentik-" + name]
    data = plain(field(config, "data", name + ".yaml"))
    assert "group: !Find [authentik_core.group, [name, homelab-owner]]" in data
    items = yaml.safe_load(without_reference_tags(data))["entries"]
    entries_by_id = {entry["id"]: entry for entry in items if "id" in entry}
    assert entries_by_id["app"]["attrs"]["policy_engine_mode"] == "any"
    bindings = [e for e in items if e["model"] == "authentik_policies.policybinding"]
    (owner,) = [b for b in bindings if isinstance(b["identifiers"]["group"], list)]
    assert owner["identifiers"] == {
        "target": "app",
        "group": ["authentik_core.group", ["name", "homelab-owner"]],
    }
    assert owner["attrs"] == {
        "order": 10000,
        "enabled": True,
        "negate": False,
        "failure_result": False,
    }
    expected = {name + "-administrators", name + "-monitors"}
    if tier == "common":
        expected.add("rabbitmq-common-developers-spi-triage")
        expected.add("rabbitmq-common-developers-wishlist")
        expected.add("rabbitmq-common-developers-authwall")
        expected.add("rabbitmq-common-developers-blog-updates-worker")
        expected.add("rabbitmq-common-developers-wiki-openapi-worker")
    assert {
        e["identifiers"]["name"] for e in items if e["model"] == "authentik_core.group"
    } == expected
    expression = entries_by_id["profile"]["attrs"]["expression"]
    assert f'if "homelab-owner" in groups or "{name}-administrators" in groups:' in expression
    assert (
        'roles.extend(["tag:administrator", "configure:*/*", "read:*/*", "write:*/*"])'
        in expression
    )
    assert f'"{name}." + role' in expression
    assert "is_superuser" not in expression and "username" not in expression


@pytest.mark.parametrize(
    ("name", "namespace"),
    [
        ("spi-triage", "automation"),
        ("wishlist", "wishlist"),
        ("authwall", "identity"),
        ("blog-updates-worker", "automation"),
        ("wiki-openapi-worker", "automation"),
    ],
)
def test_application_tenant_is_scoped_to_worker(name: str, namespace: str) -> None:
    """Scope each tenant to its own application, never to the shared n8n runtime."""
    resources = render()
    assert (
        field(resources["Vhost", name], "spec", "rabbitmqClusterReference", "name")
        == "rabbitmq-common"
    )
    assert field(resources["Vhost", name], "spec", "limits") == {
        "connections": 4,
        "queues": 2,
    }
    for suffix in ("work", "dead"):
        queue = resources["Queue", name + "-" + suffix]
        assert field(queue, "spec", "vhost") == name
        assert field(queue, "spec", "type") == "classic"
        assert field(queue, "spec", "durable") is True
        assert field(queue, "spec", "deletionPolicy") == "retain"
    work = resources["Binding", name + "-work"]
    assert field(work, "spec", "vhost") == name
    assert field(work, "spec", "source") == "events"
    assert field(work, "spec", "routingKey") == field(work, "spec", "destination") == "work"
    policy = resources["Policy", name]
    assert field(policy, "spec", "vhost") == name
    assert field(policy, "spec", "pattern") == "^work$"
    assert field(policy, "spec", "definition", "dead-letter-exchange") == "failures"
    assert field(policy, "spec", "definition", "dead-letter-routing-key") == "dead"
    binding = resources["Binding", name + "-dead"]
    assert field(binding, "spec", "vhost") == name
    assert field(binding, "spec", "source") == "failures"
    assert (
        field(binding, "spec", "destination")
        == field(resources["Queue", name + "-dead"], "spec", "name")
        == "dead"
    )
    assert field(binding, "spec", "routingKey") == "dead"
    assert field(resources["Permission", name], "spec", "permissions") == {
        "configure": "^$",
        "write": "^events$",
        "read": "^work$",
    }
    assert field(resources["NetworkPolicy", "amqp-" + name], "spec", "ingress") == [
        {
            "from": [
                {
                    "namespaceSelector": {
                        "matchLabels": {"kubernetes.io/metadata.name": namespace}
                    },
                    "podSelector": {"matchLabels": {"app": name}},
                }
            ],
            "ports": [{"port": 5671}],
        }
    ]
    secret = resources["Secret", "socrat-rabbitmq-" + name]
    assert field(secret, "metadata", "namespace") == namespace
    assert "data" not in secret and "stringData" not in secret


@pytest.mark.parametrize("app", ["wishlist", "socrat-bot"])
def test_wishlist_notifications_are_opt_in(app: str) -> None:
    """Only the opt-in worker receives AMQP credentials. Link data stays with the bot."""
    args = [
        "helm",
        "template",
        app,
        str(ROOT / "charts" / app),
        "-n",
        app,
        "-f",
        str(ROOT / "deploy" / app / "values.yaml"),
        "--show-only",
        "templates/deployment.yaml",
    ]
    chart = yaml.safe_load((ROOT / "charts" / app / "values.yaml").read_text())
    assert chart["wishlistNotifications"] is False
    production = subprocess.check_output(args, text=True)
    assert "wishlist-notifications" in production
    if app == "wishlist":
        assert "socrat-rabbitmq-" not in production
        assert 'WISHLIST_BOT_TRANSPORT, value: "amqp"' in production
        args.extend(["--set", "botTransport=http"])
    else:
        assert "socrat-rabbitmq-responder-bot-wishlist" in production
        args.extend(["--set-json", "botChannels=[]"])
    disabled = subprocess.check_output([*args, "--set", "wishlistNotifications=false"], text=True)
    assert "wishlist-notifications" not in disabled
    rendered = subprocess.check_output([*args, "--set", "wishlistNotifications=true"], text=True)
    (doc,) = (
        resource
        for resource in yaml.safe_load_all(rendered)
        if resource and resource["kind"] == "Deployment" and resource["metadata"]["name"] == app
    )
    template = doc["spec"]["template"]
    pod = template["spec"]
    mounts = {c["name"]: {v["name"] for v in c.get("volumeMounts", [])} for c in pod["containers"]}
    projections = {
        v["name"]: {entry["key"] for entry in v.get("secret", {}).get("items", [])}
        for v in pod["volumes"]
    }
    assert "links.json" not in rendered
    if app == "wishlist":
        assert template["metadata"]["labels"]["app"] == "wishlist"
        assert "socrat-rabbitmq-wishlist" in rendered
        assert mounts["wishlist-notifications"] == {"pg-ca", "rabbitmq", "notify"}
        assert not mounts["wishlist"].intersection({"rabbitmq", "notify"})
        assert "pairing" in mounts[app]
        assert projections["pairing"] == {"pairing"} and projections["notify"] == {"key"}
    else:
        assert projections["notify"] == {"key", "pairing"} and "notify" in mounts[app]
        assert "socrat-rabbitmq-wishlist" not in rendered


def test_bot_lanes() -> None:
    """Keep bot replies and producer commands on opposite sides of each ACL."""
    resources = render()
    host = "rabbitmq-common.rabbitmq.svc.cluster.local"
    assert host in entries(field(resources["Certificate", "rabbitmq-common"], "spec", "dnsNames"))
    for lane, namespace, app in (
        ("bot-alerts", "automation", "bot-alerts"),
        ("bot-failures", "automation", "bot-failures"),
        ("bot-releases", "socrat-bot", "release-observer"),
        ("bot-spi", "automation", "spi-triage"),
        ("bot-wishlist", "wishlist", "wishlist"),
    ):
        responder = "responder-" + lane
        wishlist = lane == "bot-wishlist"
        queues = {
            field(resource, "spec", "name")
            for (kind, _), resource in resources.items()
            if kind == "Queue" and field(resource, "spec", "vhost") == lane
        }
        expected = {"work", "dead", "results"}
        if wishlist:
            expected.add("retry.30s")
        assert queues == expected
        limits = {"queues": len(queues), "connections": 8}
        assert field(resources["Vhost", lane], "spec", "limits") == limits
        if wishlist:
            retry = lane + "-retry.30s"
            assert field(resources["Queue", retry], "spec", "type") == "quorum"
            assert field(resources["Binding", retry], "spec", "routingKey") == "work"
            assert field(resources["Binding", retry], "spec", "source") == "retry"
            assert field(resources["Policy", lane + "-retry"], "spec", "definition") == {
                "message-ttl": 30000,
                "dead-letter-exchange": "events",
                "dead-letter-routing-key": "work",
                "dead-letter-strategy": "at-least-once",
                "overflow": "reject-publish",
            }
        ingress = field(resources["NetworkPolicy", "amqp-" + lane], "spec", "ingress", 0)
        assert field(ingress, "ports") == [{"port": 5671}]
        assert field(ingress, "from") == [
            {
                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": ns}},
                "podSelector": {"matchLabels": {"app": label}},
            }
            for ns, label in ((namespace, app), ("socrat-bot", "socrat-bot"))
        ]
        for user, target, write, read in (
            (lane, namespace, "events", "results"),
            (responder, "socrat-bot", "(responses|retry)" if wishlist else "responses", "work"),
        ):
            assert field(resources["User", user], "spec", "usernameFromMeta") is True
            secret = "socrat-rabbitmq-" + user
            assert field(resources["Secret", secret], "metadata", "namespace") == target
            job = resources["CronJob", "deliver-" + secret]
            pod = field(job, "spec", "jobTemplate", "spec", "template", "spec")
            assert field(pod, "containers", 0, "env") == [
                {"name": "TARGET", "value": f"{target}/secrets/{secret}"},
                {"name": "TENANT", "value": lane},
                {"name": "HOST", "value": host},
            ]
            sources = field(pod, "volumes", 1, "projected", "sources")
            assert field(sources, 0, "secret", "name") == "rabbitmq-ca"
            assert field(sources, 1, "secret", "name") == f"{user}-user-credentials"
            permission = resources["Permission", user]
            assert field(permission, "spec", "vhost") == lane
            assert field(permission, "spec", "userReference", "name") == user
            assert field(permission, "spec", "permissions") == {
                "configure": "^$",
                "write": f"^{write}$",
                "read": f"^{read}$",
            }
        for queue, source in (
            ("work", "events"),
            ("results", "responses"),
            ("dead", "failures"),
        ):
            binding = resources["Binding", lane + "-" + queue]
            assert field(binding, "spec", "source") == source
            assert field(binding, "spec", "routingKey") == queue
            assert field(binding, "spec", "destination") == queue
            assert field(binding, "spec", "vhost") == lane
            queue_spec = field(resources["Queue", lane + "-" + queue], "spec")
            assert field(queue_spec, "durable") is True
            assert field(queue_spec, "vhost") == lane
            assert field(queue_spec, "deletionPolicy") == "retain"
        if lane in {"bot-alerts", "bot-failures"}:
            bounded = field(resources["Policy", lane + "-fresh-work"], "spec")
            assert field(bounded, "pattern") == "^work$"
            assert field(bounded, "definition", "max-length") == (3 if lane == "bot-alerts" else 1)
            assert field(bounded, "definition", "message-ttl") == 300000
        policy = field(resources["Policy", lane], "spec")
        assert field(policy, "pattern") == "^(work|results)$"
        assert field(policy, "definition", "dead-letter-exchange") == "failures"
        assert field(policy, "definition", "dead-letter-routing-key") == "dead"
        assert field(resources["OperatorPolicy", lane], "spec", "definition") == {
            "max-length-bytes": 268435456,
            "overflow": "reject-publish",
        }


def test_delivery_pins_projection_and_checks_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use only one Kubernetes projection and never deliver the opposite role's credentials."""
    project = runpy.run_path(str(ROOT / "charts/rabbitmq-platform/files/deliver.py"))[
        "read_projection"
    ]
    generation = tmp_path / "..generation"
    generation.mkdir()
    (tmp_path / "..data").symlink_to(generation)
    ca = ca_pem("AMQP test CA")
    overlap = ca_pem("AMQP rollover CA")
    (generation / "ca.crt").write_text(ca)
    monkeypatch.delenv("TENANT", raising=False)
    assert project(tmp_path, "", "rabbitmq-system/secrets/socrat-rabbitmq-ca") == {"ca.crt": ca}
    monkeypatch.setenv("TENANT", "bot-spi")
    monkeypatch.setenv("HOST", "rabbitmq-common.rabbitmq.svc.cluster.local")
    target = "socrat-bot/secrets/socrat-rabbitmq-responder-bot-spi"
    (generation / "username").write_text("responder-bot-spi")
    (generation / "password").write_text("fixture")
    values = project(tmp_path, overlap.strip(), target)
    assert values["ca.crt"] == ca + overlap
    assert values["RABBITMQ_CA_SHA256"] == hashlib.sha256((ca + overlap).encode()).hexdigest()
    assert values["RABBITMQ_VHOST"] == "bot-spi"
    assert values["RABBITMQ_PORT"] == "5671"
    assert values["RABBITMQ_USERNAME"] == "responder-bot-spi"
    (generation / "username").write_text("bot-spi")
    with pytest.raises(SystemExit, match="invalid tenant credentials"):
        project(tmp_path, "", target)
    (generation / "username").write_text("responder-bot-spi")
    monkeypatch.setenv("TENANT", "bot-alerts")
    with pytest.raises(SystemExit, match="invalid tenant credentials"):
        project(tmp_path, "", target)


def test_bot_transport_opt_in() -> None:
    """Only the opt-in bot container should see the responder directory."""
    for channels in ([], ["bot-spi", "bot-alerts"]):
        output = subprocess.run(
            [
                "helm",
                "template",
                "socrat-bot",
                "charts/socrat-bot",
                "-f",
                "deploy/socrat-bot/values.yaml",
                "--set-json",
                f"botChannels={json.dumps(channels)}",
            ],
            cwd=ROOT,
            text=True,
            check=True,
            capture_output=True,
        ).stdout
        assert output.count("BOT_AMQP_CHANNELS") == int(bool(channels))
        assert output.count("socrat-rabbitmq-responder-") == len(channels)
        assert "socrat-rabbitmq-bot-" not in output
        if channels:
            assert "/run/bot-amqp/bot-spi" in output
            assert "socrat-rabbitmq-responder-bot-wishlist" not in output


def test_responder_job_name_limit() -> None:
    """Reject responder names that leave no room for the CronJob suffix."""
    render(
        "--set", "tenants[7].name=bot-incident-alerts", reject="delivery CronJob name exceeds 52"
    )


def test_bot_transport_requires_pod_network() -> None:
    """Prevent a relay rollback from stranding active AMQP consumers."""
    result = subprocess.run(
        [
            "helm",
            "template",
            "socrat-bot",
            "charts/socrat-bot",
            "--set",
            "telegramRelay.routeBot=false,botChannels={bot-spi}",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert result.returncode != 0
    assert "botChannels requires telegramRelay.routeBot" in result.stderr
