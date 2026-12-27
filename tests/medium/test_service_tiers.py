"""Validate the service register against the repository, without querying production."""

import json
from graphlib import TopologicalSorter
from pathlib import Path

import yaml

from ci.quality.closed_root_backend import entries, plain, view

WINDOW_DAYS = 30
SLOT_SECONDS = 60
ROOT = Path(__file__).resolve().parents[2]
REGISTER = view(yaml.safe_load((ROOT / "docs/platform/service-tiers.yaml").read_text()))
SERVICES = view(REGISTER["services"])
TIERS = view(REGISTER["tiers"])
CRITICAL = {"mesh", "etcd", "api", "dns", "alert-delivery"}
FAILOVER = {"ingress", "authentik", "pg-critical"}


def _sources(row: dict[str, object]) -> list[str]:
    """Resolve register paths only within the repository."""
    sources = [plain(path) for path in entries(row["sources"])]
    assert sources
    for path in [*sources, plain(row["runbook"])]:
        local = (ROOT / path).resolve()
        assert local.is_relative_to(ROOT), path
        assert local.is_file(), path
    return sources


def test_ownership_and_evidence_paths() -> None:
    """Require both a client outcome and an explicit verification gap for each service."""
    assert plain(REGISTER["decision_owner"]).strip()
    dashboards = ROOT / "charts/monitoring-k3s/dashboards"
    template = (
        ROOT / "charts/monitoring-k3s/templates/socrat-dashboard.yaml"
    ).read_text()
    for name, value in SERVICES.items():
        row = view(value)
        assert plain(row["decision_owner"]).strip(), name
        assert plain(row["recovery_owner"]).strip(), name
        domains = entries(row["failure_domains"])
        assert domains and all(plain(domain).strip() for domain in domains), name
        assert row["tier"] in TIERS, name
        assert plain(row["outcome"]).strip(), name
        assert plain(row["gap"]).strip(), name
        assert type(row["issue"]) is int, name
        assert row["issue"] > 0, name
        assert _sources(row)
        key = plain(row["dashboard"])
        assert f'"{key}"' in template
        assert (
            json.loads((dashboards / f"{key}.json").read_text())["uid"]
            == f"socrat-{key}"
        )


def test_lower_tier_dependencies_need_a_tracking_issue() -> None:
    """Reject dangling edges, cycles, untracked dependencies and stale exceptions."""
    rank = {"T0": 0, "T1": 1, "T2": 2, "T3": 3}
    assert rank.keys() == TIERS.keys()
    graph: dict[str, set[str]] = {}
    for name, value in SERVICES.items():
        row = view(value)
        deps = {plain(dep) for dep in entries(row["requires"])}
        assert deps <= SERVICES.keys(), name
        graph[name] = deps
        weaker = {
            dep
            for dep in deps
            if rank[plain(view(SERVICES[dep])["tier"])] > rank[plain(row["tier"])]
        }
        issues = view(row.get("weaker_dependencies", {}))
        assert issues.keys() == weaker, name
        assert all(type(issue) is int and issue > 0 for issue in issues.values())
    assert set(TopologicalSorter(graph).static_order()) == SERVICES.keys()
    assert {"bot", "automation", "nfs"} <= graph["alert-delivery"]
    assert {"redis", "pg-common"} <= graph["automation"]
    assert "pg-common" in graph["bot"]


def test_critical_scope_and_whole_minute_budgets() -> None:
    """Keep the tier review and the operator budget table consistent."""
    assert TIERS.keys() == {"T0", "T1", "T2", "T3"}
    for tier, expected in (("T0", CRITICAL), ("T1", FAILOVER)):
        assert {
            k for k, row in SERVICES.items() if view(row)["tier"] == tier
        } == expected
    assert REGISTER["slot_seconds"] == SLOT_SECONDS
    assert REGISTER["window_days"] == WINDOW_DAYS
    minutes = WINDOW_DAYS * 24 * 60
    for tier, expected_points, expected_minutes in (
        ("T0", 9990, 43),
        ("T1", 9990, 43),
        ("T2", 9950, 216),
    ):
        points = view(TIERS[tier])["success_basis_points"]
        assert type(points) is int and points == expected_points
        assert minutes * (10000 - points) // 10000 == expected_minutes
    assert view(TIERS["T3"])["success_basis_points"] is None


def _domains(service: str) -> set[str]:
    """Return the failure domains shared by consumers of the register."""
    return {plain(x) for x in entries(view(SERVICES[service])["failure_domains"])}


def test_alert_delivery_shared_domains() -> None:
    """Expose correlated host, storage and database loss on the paging path."""
    values = view(yaml.safe_load((ROOT / "charts/prometheus/values.yaml").read_text()))
    stack = view(values["kube-prometheus-stack"])
    spec = view(view(stack["prometheus"])["prometheusSpec"])
    host = plain(view(spec["nodeSelector"])["kubernetes.io/hostname"])
    delivery = _domains("alert-delivery")
    assert host in delivery & _domains("api")
    assert "shared-nfs" in delivery & _domains("nfs")
    assert "pg-common" in delivery & _domains("automation") & _domains("bot")


def test_api_and_etcd_shared_host() -> None:
    """Keep the shared host visible separately from the quorum dependency."""
    api = _domains("api")
    voters = _domains("etcd")
    assert "voter-quorum" in api & voters
    assert {host for host in api & voters if host.startswith("socrat-")} == {"socrat-0"}
