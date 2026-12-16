"""Check the deployed Overview query budget and stateless reader placement."""

import json
import subprocess
from pathlib import Path
from typing import cast

import yaml

PHASE_PANEL_ID = 22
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
    assert join["id"] == "joinByField"
    assert join["options"]["byField"] == "Time"
    assert join["options"]["mode"] == "outer"
    assert organize["id"] == "organize"
    assert [o["matcher"] for o in pods["fieldConfig"]["overrides"]] == [
        {"id": "byName", "options": name} for name in ("Running", "Pending", "Unknown", "Failed")
    ]
    assert organize["options"]["indexByName"] == {
        "Time": 0,
        "Running": 1,
        "Pending": 2,
        "Unknown": 3,
        "Failed": 4,
    }
    assert pods["fieldConfig"]["defaults"]["unit"] == "short"
    for panel in (panels[25], api):
        (request,) = panel["targets"]
        assert request["interval"] == "30s"
        assert "[$__rate_interval]" in request["expr"]
    (target,) = api["targets"]
    assert target["expr"].count("apiserver_request_total") == 1
    assert "sum by (class)" in target["expr"]
    assert 'code=~"[1-5][0-9]{2}"' in target["expr"]
    assert "or vector" not in target["expr"]
    assert target["legendFormat"] == "{{class}}xx"
    assert api["fieldConfig"]["defaults"]["unit"] == "reqps"
    for panel in (pods, api):
        assert panel["fieldConfig"]["defaults"]["custom"]["stacking"]["mode"] == "percent"


def test_cpu_rate_windows_cover_native_exporters() -> None:
    """Use the slower 15s cadence without changing the instant core count."""
    dashboard = json.loads((ROOT / "charts/monitoring-k3s/dashboards/overview.json").read_text())
    panels = {panel["id"]: panel for panel in dashboard["panels"]}
    for panel_id in (13, 27):
        targets = {target["refId"]: target for target in panels[panel_id]["targets"]}
        for ref in ("A", "B"):
            assert targets[ref]["interval"] == "15s"
            assert "[$__rate_interval]" in targets[ref]["expr"]
    assert "interval" not in panels[27]["targets"][2]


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


def test_recorded_phase_counts(tmp_path: Path) -> None:
    """Record panel 22 counts without inventing missing phases or retaining pod labels."""
    rules = rendered("monitoring-k3s", "rules", "monitoring-k3s-shared-registry", "PrometheusRule")
    spec = cast("dict[str, list[dict[str, object]]]", rules["spec"])
    (group,) = (g for g in spec["groups"] if g["name"] == "socrat.overview.pods")
    assert group["interval"] == "30s"
    (rule,) = cast("list[dict[str, str]]", group["rules"])
    config = rendered(
        "monitoring-k3s", "socrat-dashboard", "socrat-overview-dashboard", "ConfigMap"
    )
    panels = json.loads(cast("dict[str, str]", config["data"])["socrat-overview.json"])["panels"]
    panel = next(p for p in panels if p["id"] == PHASE_PANEL_ID)
    assert rule["expr"] == panel["targets"][0]["expr"]
    (tmp_path / "rules.yaml").write_text(yaml.safe_dump({"groups": [group]}))
    (tmp_path / "test.yaml").write_text("""rule_files: [rules.yaml]
evaluation_interval: 30s
tests:
  - interval: 30s
    input_series:
      - series: 'kube_pod_status_phase{pod="a",phase="Running"}'
        values: '0 1 stale'
      - series: 'kube_pod_status_phase{pod="b",phase="Running"}'
        values: '1 1 stale'
      - series: 'kube_pod_status_phase{pod="a",phase="Pending"}'
        values: '1 0 stale'
      - series: 'kube_pod_status_phase{pod="c",phase="Succeeded"}'
        values: '1 1 1'
    promql_expr_test:
      - expr: socrat:kube_pod_status_phase:sum
        eval_time: 0s
        exp_samples:
          - labels: 'socrat:kube_pod_status_phase:sum{phase="Running"}'
            value: 1
          - labels: 'socrat:kube_pod_status_phase:sum{phase="Pending"}'
            value: 1
      - expr: socrat:kube_pod_status_phase:sum
        eval_time: 30s
        exp_samples:
          - labels: 'socrat:kube_pod_status_phase:sum{phase="Running"}'
            value: 2
          - labels: 'socrat:kube_pod_status_phase:sum{phase="Pending"}'
            value: 0
      - expr: socrat:kube_pod_status_phase:sum
        eval_time: 1m
        exp_samples: []
""")
    subprocess.run(["promtool", "test", "rules", "test.yaml"], cwd=tmp_path, check=True)


def test_live_breakdown_reuses_panels_without_changing_historical_queries() -> None:
    """Keep the phase source visible next to its consumer and isolate the short recording."""
    config = rendered(
        "monitoring-k3s", "live-breakdown", "socrat-live-breakdown-dashboard", "ConfigMap"
    )
    live = json.loads(cast("dict[str, str]", config["data"])["socrat-live-breakdown.json"])
    overview = json.loads((ROOT / "charts/monitoring-k3s/dashboards/overview.json").read_text())
    (link,) = [item for item in overview["links"] if item["url"] == f"/d/{live['uid']}"]
    assert link["keepTime"] is False
    assert live["links"][0]["url"] == f"/d/{overview['uid']}"
    assert live["time"] == {"from": "now-3h", "to": "now"}
    assert live["timepicker"]["hidden"] is True
    assert live["refresh"] == "30s"
    originals = {panel["id"]: panel for panel in overview["panels"]}
    pods, share, api, responses = live["panels"]
    assert [pods["id"], share["id"], api["id"], responses["id"]] == [22, 335, 25, 336]
    assert pods["gridPos"]["y"] == share["gridPos"]["y"] == 0
    assert share["targets"][0]["panelId"] == pods["id"]
    assert pods["targets"][0]["expr"] == "socrat:kube_pod_status_phase:sum"
    assert "kube_pod_status_phase{" not in json.dumps(live)
    for panel in live["panels"]:
        original = originals[panel["id"]]
        assert panel["fieldConfig"] == original["fieldConfig"]
        if panel["id"] != PHASE_PANEL_ID:
            assert panel["targets"] == original["targets"]


def test_cpu_share_excludes_cores_without_rates(tmp_path: Path) -> None:
    """A returning host adds capacity before it has enough samples for a CPU rate."""
    dashboard = json.loads((ROOT / "charts/monitoring-k3s/dashboards/overview.json").read_text())
    panels = {p["id"]: p for p in dashboard["panels"]}
    cluster = panels[13]["targets"][1]["expr"]
    card = panels[27]["targets"][0]["expr"]
    assert cluster in card
    cases = []
    for expr, labels, value in [
        (cluster, "{}", 50),
        (card, '{resource="CPU"}', 50),
        (panels[27]["targets"][2]["expr"], "{}", 2),
    ]:
        cases.append(
            {
                "expr": expr.replace("$__rate_interval", "1m"),
                "eval_time": "45s",
                "exp_samples": [{"labels": labels, "value": value}],
            }
        )
    series = 'node_cpu_seconds_total{job="node-exporter",mode="idle",cpu="0",instance="%s"}'
    inputs = [
        {"series": series % "steady", "values": "100 107.5 115 122.5"},
        {"series": series % "returning", "values": "_ _ _ 10"},
    ]
    suite = {
        "evaluation_interval": "15s",
        "tests": [{"interval": "15s", "input_series": inputs, "promql_expr_test": cases}],
    }
    (tmp_path / "cpu.yaml").write_text(yaml.safe_dump(suite))
    subprocess.run(["promtool", "test", "rules", "cpu.yaml"], cwd=tmp_path, check=True)


def test_recorded_api_rates(tmp_path: Path) -> None:
    """Keep raw status codes, handle resets per counter and exclude non-HTTP classes."""
    rules = rendered("monitoring-k3s", "rules", "monitoring-k3s-shared-registry", "PrometheusRule")
    groups = cast("dict[str, list[dict[str, object]]]", rules["spec"])["groups"]
    (group,) = (g for g in groups if g["name"] == "socrat.overview.api")
    assert group["query_offset"] == "15s"
    assert group["interval"] == "30s"
    (rule,) = cast("list[dict[str, str]]", group["rules"])
    dashboard = json.loads((ROOT / "charts/monitoring-k3s/dashboards/overview.json").read_text())
    panels = {p["id"]: p for p in dashboard["panels"]}
    assert rule["expr"] == panels[25]["targets"][0]["expr"].replace("$__rate_interval", "2m")
    (tmp_path / "rules.yaml").write_text(yaml.safe_dump({"groups": [group]}))
    (tmp_path / "test.yaml").write_text("""rule_files: [rules.yaml]
evaluation_interval: 30s
fuzzy_compare: true
tests:
  - interval: 30s
    input_series:
      - series: 'apiserver_request_total{job="apiserver",code="200",instance="a"}'
        values: '90 120 150 30 600'
      - series: 'apiserver_request_total{job="apiserver",code="200",instance="b"}'
        values: '120+60x4'
      - series: 'apiserver_request_total{job="apiserver",code="201"}'
        values: '60+30x4'
      - series: 'apiserver_request_total{job="apiserver",code="0"}'
        values: '60+30x4'
      - series: 'apiserver_request_total{job="apiserver",code="500"}'
        values: '60+0x4'
      - series: 'apiserver_request_total{job="other",code="404"}'
        values: '120+60x4'
    promql_expr_test:
      - expr: socrat:apiserver_requests_by_code:rate2m
        eval_time: 0s
        exp_samples: []
      - expr: socrat:apiserver_requests_by_code:rate2m
        eval_time: 2m
        exp_samples:
          - labels: 'socrat:apiserver_requests_by_code:rate2m{code="200"}'
            value: 3
          - labels: 'socrat:apiserver_requests_by_code:rate2m{code="201"}'
            value: 1
          - labels: 'socrat:apiserver_requests_by_code:rate2m{code="0"}'
            value: 1
          - labels: 'socrat:apiserver_requests_by_code:rate2m{code="500"}'
            value: 0
      - expr: >-
          sum by (class) (label_replace(
          socrat:apiserver_requests_by_code:rate2m{code=~"[1-5][0-9]{2}"},
          "class", "$1", "code", "([1-5])[0-9]{2}"))
        eval_time: 2m
        exp_samples:
          - labels: '{class="2"}'
            value: 4
          - labels: '{class="5"}'
            value: 0
""")
    subprocess.run(["promtool", "test", "rules", "test.yaml"], cwd=tmp_path, check=True)
