"""Render the production chart and verify the rescue path stays isolated."""

import re
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
EXPECTED_PROXY_LOCATIONS = 3
RESCUE_SAMPLE_LIMIT = 3


def test_rescue_is_a_bounded_fork_not_a_second_scraper() -> None:
    """The primary is not rerouted and Grafana cannot submit metrics via the datasource."""
    chart = ROOT / "charts/prometheus"
    rendered = subprocess.check_output(
        [
            "helm",
            "template",
            "kube-prometheus-stack",
            str(chart),
            "-f",
            str(chart / "alert-graphs.values.yaml"),
        ],
        text=True,
    )
    resources = {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(rendered) if d}
    collector = yaml.safe_load(
        resources["ConfigMap", "software-update-otel"]["data"]["collector.yaml"]
    )
    pipelines = collector["service"]["pipelines"]
    shadow = pipelines["metrics/shadow_canary"]
    assert shadow["receivers"] == pipelines["metrics"]["receivers"]
    assert "exporters" not in pipelines["metrics"], "primary inherits the original exporter"
    base = yaml.safe_load((ROOT / "deploy/monitoring/otel/cluster.yaml").read_text())
    primary = base["service"]["pipelines"]["metrics"]
    assert primary["exporters"] == ["otlp_http/metrics"]
    assert set(primary["exporters"]) <= base["exporters"].keys()

    assert set(primary["processors"]) <= base["processors"].keys()
    assert shadow["processors"] == ["filter/shadow_canary", "batch/metrics"]
    assert shadow["processors"][-1] in base["processors"]
    assert shadow["exporters"] == ["otlp_http/shadow_canary"]
    queue = collector["exporters"][shadow["exporters"][0]]["sending_queue"]
    assert queue["block_on_overflow"] is False
    assert queue["queue_size"] == 8 * 1024**2
    data = resources["ConfigMap", "metrics-shadow-query-datasource-v1"]["data"]
    source = yaml.safe_load(data["metrics-shadow.yaml"])["datasources"][0]
    assert not source["isDefault"]
    assert source["url"] == "http://metrics-shadow-query-v1:8080"
    proxy = resources["ConfigMap", "metrics-shadow-query-v1"]["data"]["nginx.conf"]
    assert re.search(r"\blocation\s+/\s*\{\s*return\s+403;\s*\}", proxy)
    assert "otlp" not in proxy
    locations = re.findall(r"\blocation\s+([^{};]+?)\s*\{", proxy)
    locations = [" ".join(location.split()) for location in locations]
    assert len(locations) == EXPECTED_PROXY_LOCATIONS, locations
    assert "= /health" in locations
    assert "/" in locations
    (allowed,) = re.findall(r"location ~\s+(\S+)\s*\{", proxy)
    allowed_python_regex = allowed.replace("[[:alnum:]_]", "[A-Za-z0-9_]")
    route = re.compile(allowed_python_regex)
    for path in ("/api/v1/query", "/api/v1/query_range", "/api/v1/label/job/values"):
        assert route.search(path), path
    for path in (
        "/-/quit",
        "/api/v1/admin/tsdb/delete_series",
        "/api/v1/write",
        "/api/v1/otlp",
        "/prefix/api/v1/query",
        "/api/v1/query/extra",
    ):
        assert not route.search(path), path
    pod = resources["Deployment", "metrics-shadow-v1"]["spec"]["template"]["spec"]
    assert pod["nodeSelector"]["kubernetes.io/hostname"] == "socrat-5"
    assert pod["automountServiceAccountToken"] is False
    args = pod["containers"][0]["args"]
    assert "--storage.tsdb.retention.time=24h" in args
    assert "--storage.tsdb.retention.size=8GB" in args
    pvc = resources["PersistentVolumeClaim", "metrics-shadow-v1"]
    assert pvc["spec"]["resources"]["requests"]["storage"] == "12Gi"
    assert (
        pvc["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]
        == "Prune=false,Delete=false"
    )
    prom = yaml.safe_load(resources["ConfigMap", "metrics-shadow-v1"]["data"]["prometheus.yml"])
    witness, workflow = prom["scrape_configs"]
    assert workflow["sample_limit"] == RESCUE_SAMPLE_LIMIT
    assert (
        workflow["metric_relabel_configs"][-1]["replacement"] == "rescue_source_n8n_activity_starts"
    )
    assert witness["job_name"] == "rescue-vpn-source"
    assert witness["params"] == {"collect[]": ["textfile"]}
    assert witness["sample_limit"] == RESCUE_SAMPLE_LIMIT
    keep, rename = witness["metric_relabel_configs"]
    assert keep["action"] == "keep"
    assert "email" not in keep["regex"]
    assert rename["target_label"] == "__name__"
    assert rename["replacement"] == "rescue_source_vpn_${1}"
