"""Check the deployed Overview query budget and stateless reader placement."""

import json
import subprocess
from pathlib import Path
from typing import cast

import yaml

ROOT = Path(__file__).resolve().parents[2]


def rendered(chart: str, template: str, name: str, kind: str) -> dict[str, object]:
    """Render with the same values overlay as Argo CD."""
    path = ROOT / "charts" / chart
    output = subprocess.check_output(
        [
            "helm",
            "template",
            chart,
            str(path),
            "-n",
            "cattle-monitoring-system",
            "-f",
            str(path / "alert-graphs.values.yaml"),
            "--show-only",
            f"templates/{template}.yaml",
        ],
        text=True,
    )
    return cast(
        "dict[str, object]",
        next(
            doc
            for doc in yaml.safe_load_all(output)
            if doc and doc["kind"] == kind and doc["metadata"]["name"] == name
        ),
    )


def test_breakdown_query_budget() -> None:
    """Reuse pod counts and fetch all HTTP classes with one selector."""
    config = rendered(
        "monitoring-k3s", "socrat-dashboard", "socrat-overview-dashboard", "ConfigMap"
    )
    config_data = cast("dict[str, object]", config["data"])
    dashboard = json.loads(cast("str", config_data["socrat-overview.json"]))
    panels = {p["id"]: p for p in dashboard["panels"]}
    assert dashboard["refresh"] == "30s"
    pods, api = panels[335], panels[336]
    assert pods["datasource"]["uid"] == "-- Dashboard --"
    (source,) = pods["targets"]
    (phase,) = panels[source["panelId"]]["targets"]
    assert phase["legendFormat"] == "{{phase}}"
    assert 'phase=~"Running|Pending|Failed|Unknown"' in phase["expr"]
    join, organize = pods["transformations"]
    assert join["id"] == "joinByField" and join["options"]["byField"] == "Time"
    assert organize["options"]["indexByName"] == {
        "Time": 0,
        "Running": 1,
        "Pending": 2,
        "Unknown": 3,
        "Failed": 4,
    }
    assert pods["fieldConfig"]["defaults"]["unit"] == "short"
    (target,) = api["targets"]
    assert target["expr"].count("apiserver_request_total") == 1
    assert "sum by (class)" in target["expr"]
    assert 'code=~"[1-5][0-9]{2}"' in target["expr"]
    assert "or vector" not in target["expr"]
    assert target["legendFormat"] == "{{class}}xx"
    assert api["fieldConfig"]["defaults"]["unit"] == "reqps"
    for panel in (pods, api):
        assert panel["fieldConfig"]["defaults"]["custom"]["stacking"]["mode"] == "percent"


def test_stateless_query_placement() -> None:
    """Allow the rolling replacement without selecting the capacity-constrained host."""
    spec = cast(
        "dict[str, object]", rendered("thanos", "components", "thanos-query", "Deployment")["spec"]
    )
    template = cast("dict[str, object]", cast("dict[str, object]", spec["template"])["spec"])
    affinity = cast(
        "dict[str, object]",
        cast("dict[str, object]", template["affinity"])["nodeAffinity"],
    )
    (term,) = cast(
        "list[dict[str, object]]",
        cast("dict[str, object]", affinity["requiredDuringSchedulingIgnoredDuringExecution"])[
            "nodeSelectorTerms"
        ],
    )
    (selector,) = cast("list[dict[str, object]]", term["matchExpressions"])
    assert selector["key"] == "kubernetes.io/hostname"
    assert set(cast("list[str]", selector["values"])) == {"socrat-0", "socrat-5"}
    rolling = cast(
        "dict[str, object]",
        cast("dict[str, object]", spec["strategy"])["rollingUpdate"],
    )
    assert rolling["maxUnavailable"] == 0
    (spread,) = cast(
        "list[dict[str, object]]",
        template["topologySpreadConstraints"],
    )
    assert spread["nodeAffinityPolicy"] == "Honor"
    assert spread["matchLabelKeys"] == ["pod-template-hash"]
    assert spread["maxSkew"] == 1


def test_prefer_local_query_with_remote_fallback() -> None:
    """Keep remote readers reachable when the local Query replica is not ready."""
    query = cast(
        "dict[str, object]", rendered("thanos", "components", "thanos-query", "Service")["spec"]
    )
    assert query["trafficDistribution"] == "PreferSameNode"
    assert query.get("internalTrafficPolicy", "Cluster") == "Cluster"
    assert query["selector"] == {"app": "thanos-query"}
    store = cast(
        "dict[str, object]", rendered("thanos", "components", "thanos-store", "Service")["spec"]
    )
    assert "trafficDistribution" not in store
