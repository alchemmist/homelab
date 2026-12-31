"""Rendered PostgreSQL selectors against CloudNativePG's generated Pod labels."""

import subprocess
from pathlib import Path

import yaml

from ci.quality.closed_root_backend import entries, view
from services.push_dispatch.sidecar import OWNERS

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts/postgres-platform"


def _render(
    chart: Path = CHART,
    *,
    release: str = "postgres-platform",
    namespace: str = "postgres",
    enabled: bool = True,
) -> list[dict[str, object]]:
    result = subprocess.run(
        [
            "helm",
            "template",
            release,
            str(chart),
            "--namespace",
            namespace,
            "--set",
            f"enabled={str(enabled).lower()}",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return [item for item in yaml.safe_load_all(result.stdout) if item]


def _matches(selector: dict[str, object], labels: dict[str, str]) -> bool:
    """Return whether one rendered Kubernetes selector matches the given labels."""
    match_label_value: object = (
        selector.get("matchLabels", {})
        if "matchExpressions" in selector
        else selector.get("matchLabels", selector)
    )
    if not isinstance(match_label_value, dict) or any(
        labels.get(str(key)) != value for key, value in match_label_value.items()
    ):
        return False
    expressions: object = selector.get("matchExpressions", [])
    if not isinstance(expressions, list):
        return False
    for expression in expressions:
        keyed = _keyed_values(expression)
        if keyed is None:
            return False
        key, operator, listed = keyed
        matched = str(key) in labels
        if (operator == "In" and (not matched or labels[str(key)] not in listed)) or (
            operator == "NotIn" and matched and labels[str(key)] in listed
        ):
            return False
        if operator not in {"In", "NotIn", "Exists", "DoesNotExist"}:
            msg = f"unsupported Kubernetes selector operator: {operator}"
            raise AssertionError(msg)
        if (operator == "Exists" and not matched) or (operator == "DoesNotExist" and matched):
            return False
    return True


def _deep(mapping: object, *keys: str) -> object:
    """Return the default empty mapping at each nested key of one rendered mapping."""
    current: object = mapping
    for key in keys:
        current = view(current).get(key, {})
    return current


def _keyed_values(expression: object) -> tuple[object, object, list[object]] | None:
    """Return key, operator and values of one rendered match expression, or None."""
    if not isinstance(expression, dict):
        return None
    values: object = expression.get("values", [])
    if not isinstance(values, list):
        return None
    return expression.get("key"), expression.get("operator"), values


def test_rendered_cnpg_services_and_policies_follow_operator_role_labels() -> None:
    """CNPG creates these Pods; role changes must move metrics endpoints, not policy scope.

    CNPG's documented Pod labels are cnpg.io/cluster and
    cnpg.io/instanceRole; promotions are modeled by changing only the
    primary role, as the operator does, which transfers the metrics
    endpoint without changing the ingress policy. Commit 77c83ffd
    retired the standalone async standby and its inbound peer grant.
    """
    objects = _render()
    services = {
        view(obj["metadata"])["name"]: obj for obj in objects if obj.get("kind") == "Service"
    }
    policies = {
        view(obj["metadata"])["name"]: obj for obj in objects if obj.get("kind") == "NetworkPolicy"
    }
    assert set(services) == {"pg-common-primary-metrics", "pg-critical-primary-metrics", "pgadmin"}
    assert set(policies) == {
        "pg-common-boardgames",
        "pg-common-monori-prestable",
        "pg-common-ingress",
        "pg-common-push-ledgers",
        "pg-critical-ingress",
        "pg-internal-ingress",
        "pg-common-writer-service-probes",
        "pg-common-n8n-activity-metrics",
        "pg-common-metrics-rescue-reader",
        "pgadmin-database-access",
        "pgadmin-web",
    }

    assert policies["pg-common-push-ledgers"]["spec"] == {
        "podSelector": {
            "matchLabels": {"cnpg.io/cluster": "pg-common", "cnpg.io/instanceRole": "primary"}
        },
        "policyTypes": ["Ingress"],
        "ingress": [
            {
                "from": [
                    {
                        "namespaceSelector": {
                            "matchLabels": {"kubernetes.io/metadata.name": "automation"}
                        },
                        "podSelector": {
                            "matchLabels": {"app": tenant, "socrat.io/push-ledger": tenant}
                        },
                    }
                    for tenant in OWNERS
                ],
                "ports": [{"port": 5432, "protocol": "TCP"}],
            }
        ],
    }
    activity = view(policies["pg-common-n8n-activity-metrics"]["spec"])
    assert activity["podSelector"] == {
        "matchLabels": {
            "cnpg.io/cluster": "pg-common",
            "cnpg.io/instanceRole": "primary",
        }
    }
    assert activity["ingress"] == [
        {
            "from": [
                {
                    "namespaceSelector": {
                        "matchLabels": {"kubernetes.io/metadata.name": "cattle-monitoring-system"}
                    },
                    "podSelector": {"matchLabels": {"app": "socrat-n8n-activity"}},
                }
            ],
            "ports": [{"port": 9187, "protocol": "TCP"}],
        }
    ]
    rescue = view(policies["pg-common-metrics-rescue-reader"]["spec"])
    assert rescue["podSelector"] == activity["podSelector"]
    assert rescue["ingress"] == [
        {
            "from": [
                {
                    "namespaceSelector": {
                        "matchLabels": {"kubernetes.io/metadata.name": "cattle-monitoring-system"}
                    },
                    "podSelector": {"matchLabels": {"app": "metrics-shadow-v1"}},
                }
            ],
            "ports": [{"port": 9187, "protocol": "TCP"}],
        }
    ]
    admin = view(policies["pgadmin-database-access"]["spec"])
    assert admin["ingress"] == [
        {"from": [{"podSelector": {"matchLabels": {"app": "pgadmin"}}}], "ports": [{"port": 5432}]}
    ]
    for tier in ("common", "critical", "internal", "critical-async", "unrelated"):
        assert _matches(view(admin["podSelector"]), {"cnpg.io/cluster": "pg-" + tier}) is (
            tier in {"common", "critical", "internal"}
        )
    pgadmin_spec = view(services["pgadmin"]["spec"])
    assert pgadmin_spec["selector"] == {"app": "pgadmin"}

    for cluster in ("pg-common", "pg-critical"):
        policy = view(policies[f"{cluster}-ingress"]["spec"])
        selected_by_policy = view(policy["podSelector"])
        selector = view(view(services[f"{cluster}-primary-metrics"]["spec"])["selector"])
        assert selector == {
            "cnpg.io/cluster": cluster,
            "cnpg.io/instanceRole": "primary",
        }
        for role in ("primary", "replica"):
            pod = {"cnpg.io/cluster": cluster, "cnpg.io/instanceRole": role}
            assert _matches(selected_by_policy, pod)
            assert _matches(selector, pod) is (role == "primary")
        promoted = {"cnpg.io/cluster": cluster, "cnpg.io/instanceRole": "primary"}
        assert _matches(selector, promoted)
        assert _matches(selected_by_policy, promoted)

    internal = {"cnpg.io/cluster": "pg-internal", "cnpg.io/instanceRole": "primary"}
    internal_spec = view(policies["pg-internal-ingress"]["spec"])
    assert _matches(view(internal_spec["podSelector"]), internal)
    assert all(view(obj["metadata"])["name"] != "pg-critical-async" for obj in objects)
    critical = entries(view(policies["pg-critical-ingress"]["spec"])["ingress"])
    assert not any(
        _deep(peer, "podSelector", "matchLabels", "cnpg.io/cluster") == "pg-critical-async"
        for rule in critical
        for peer in entries(view(rule)["from"])
    )


def test_database_client_and_probe_policy_peers_remain_narrow() -> None:
    """Render regressions guard the explicit namespaces, labels, and ports for real clients.

    The permitted probe workload is owned by the monitoring-k3s
    chart, not this one.
    """
    objects = _render()
    policies = {
        view(obj["metadata"])["name"]: obj for obj in objects if obj.get("kind") == "NetworkPolicy"
    }
    common = entries(view(policies["pg-common-ingress"]["spec"])["ingress"])
    critical = entries(view(policies["pg-critical-ingress"]["spec"])["ingress"])
    common_clients = entries(view(common[2])["from"])
    critical_clients = entries(view(critical[2])["from"])
    namespaces = {
        view(_deep(peer, "namespaceSelector", "matchLabels"))["kubernetes.io/metadata.name"]
        for peer in common_clients
        if "namespaceSelector" in view(peer)
    }
    assert namespaces == {
        "llm",
        "monori",
        "openhands",
        "wiki",
        "uptime-kuma",
        "lms",
        "automation",
        "umami",
        "socrat-bot",
        "harbor",
        "wishlist",
        "cattle-monitoring-system",
    }
    assert {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "wishlist"}},
        "podSelector": {
            "matchLabels": {
                "app.kubernetes.io/name": "wishlist-bot-worker",
                "app.kubernetes.io/instance": "wishlist",
                "app": "wishlist",
            }
        },
    } in common_clients
    assert view(common[2])["ports"] == [{"port": 5432}]
    assert view(critical[2])["ports"] == [{"port": 5432}]
    common_named = {"ipBlock" in view(peer) for peer in common_clients}
    critical_named = {"ipBlock" in view(peer) for peer in critical_clients}
    assert common_named == {False, True}
    assert critical_named == {False}

    probe = view(policies["pg-common-writer-service-probes"]["spec"])
    peer = view(entries(view(entries(probe["ingress"])[0])["from"])[0])
    assert (
        view(_deep(peer, "namespaceSelector", "matchLabels"))["kubernetes.io/metadata.name"]
        == "cattle-monitoring-system"
    )
    assert view(peer["podSelector"])["matchLabels"] == {"app": "monitoring-service-probes"}
    assert view(entries(probe["ingress"])[0])["ports"] == [{"port": 5432, "protocol": "TCP"}]

    monitor = _render(
        ROOT / "charts/monitoring-k3s",
        release="monitoring-k3s",
        namespace="cattle-monitoring-system",
        enabled=False,
    )
    deployment = next(
        obj
        for obj in monitor
        if obj.get("kind") == "Deployment"
        and view(obj["metadata"])["name"] == "monitoring-service-probes"
    )
    assert view(deployment["metadata"])["namespace"] == "cattle-monitoring-system"
    template = view(view(view(view(deployment["spec"])["template"])["metadata"])["labels"])
    assert template["app"] == "monitoring-service-probes"
    assert _matches(view(peer["podSelector"]), _labels(template))


def _labels(mapping: object) -> dict[str, str]:
    """Return one rendered label mapping narrowed to its string entries."""
    labels: dict[str, str] = {}
    for key, value in view(mapping).items():
        if isinstance(value, str):
            labels[str(key)] = value
    return labels


def test_pgadmin_uses_ordinary_issuer_dns() -> None:
    """The native OAuth client must not override its resolver or pin the issuer."""
    (deployment,) = [
        obj
        for obj in _render()
        if obj["kind"] == "Deployment" and view(obj["metadata"])["name"] == "pgadmin"
    ]
    pod = view(view(view(deployment["spec"])["template"])["spec"])
    assert "hostAliases" not in pod
    assert "dnsConfig" not in pod
    assert pod.get("dnsPolicy", "ClusterFirst") == "ClusterFirst"


def test_ledger_rules_without_wishlist() -> None:
    """Keep the paired TLS-only rules on Common even without the Wishlist reader."""
    clusters = {
        view(row["metadata"])["name"]: view(row["spec"])
        for row in _render()
        if row.get("kind") == "Cluster"
    }
    assert view(clusters["pg-common"]["postgresql"])["pg_hba"] == [
        "hostssl blog_updates_ledger blog_updates_ledger_app all scram-sha-256",
        "host all blog_updates_ledger_app all reject",
        "hostssl wiki_openapi_ledger wiki_openapi_ledger_app all scram-sha-256",
        "host all wiki_openapi_ledger_app all reject",
        "hostssl boardgames boardgames_migrator,boardgames_api all scram-sha-256",
        "host all boardgames_migrator,boardgames_api all reject",
        "hostssl monori monori_prestable all scram-sha-256",
        "host all monori_prestable all reject",
    ]
    for name in ("pg-critical", "pg-internal"):
        assert "_ledger_app" not in str(clusters[name])
