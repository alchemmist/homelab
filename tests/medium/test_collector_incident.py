"""Exercise the production collector and endpoint rules against isolated Prometheus samples."""

import shutil
import subprocess
from ipaddress import IPv4Address
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

CHART = Path(__file__).resolve().parents[2] / "charts/monitoring-k3s"
COLLECTOR = "SocratServiceProbeCollectorUnavailable"
BLOG = "SocratServiceBlogUnavailable"


def _check(alert: str, time: str, *, firing: bool) -> dict[str, object]:
    """Count firing instances, including any unexpected high-cardinality labels."""
    return {
        "expr": f'count(ALERTS{{alertname="{alert}",alertstate="firing"}})',
        "eval_time": time,
        "exp_samples": [{"labels": "{}", "value": 1}] if firing else [],
    }


def _scenario(mode: str, targets: list[str], collector_expr: str) -> dict[str, object]:
    """One scrape per service per exporter. A zero probe result is valid telemetry."""
    incomplete = {"missing", "empty", "rollout_short", "exporter_missing", "substitution"}
    expected = []
    if mode == "fanout":
        expected = [{"labels": "{}", "value": 0}]
    elif mode in incomplete | {"stale"}:
        expected = [{"labels": "{}", "value": 1}]
    series = []
    pods = ("a", "b", "c") if mode in {"rollout", "rollout_short"} else ("a", "b")
    for pod in pods:
        failed = mode == "fanout" and pod == "a"
        if mode != "exporter_missing" or pod != "a":
            series.append(
                {
                    "series": f'up{{job="service-probes-exporter",pod="{pod}"}}',
                    "values": "0x4 1x3" if failed else "1x8",
                }
            )
        if mode == "rollout_short" and pod in {"a", "b"}:
            continue
        if mode in {"empty", "rollout"} and pod == "a":
            continue
        for target in targets:
            substitute = mode == "substitution" and pod == "a" and target == "blog"
            observed = "blog-old" if substitute else target
            labels = f'{{job="service-probes",pod="{pod}",service_id="{observed}"}}'
            if mode == "missing" and pod == "a" and target == "blog":
                continue
            series.append({"series": "up" + labels, "values": "0x4 1x3" if failed else "1x8"})
            negative = mode in {"fanout", "endpoint"} and pod == "b" and target == "blog"
            values = "0x4 1x3" if negative else "1x8"
            if failed:
                values = "_x4 1x3"
            if mode == "stale" and pod == "a":
                values = "1 _x7"
            series.append({"series": "probe_success" + labels, "values": values})
    return {
        "name": mode,
        "interval": "30s",
        "input_series": series,
        "promql_expr_test": [
            {
                "expr": collector_expr,
                "eval_time": "2m",
                "exp_samples": expected,
            },
            _check(COLLECTOR, "1m30s", firing=False),
            _check(
                COLLECTOR,
                "2m",
                firing=mode in incomplete | {"fanout"},
            ),
            _check(BLOG, "2m", firing=mode in {"fanout", "endpoint"}),
            _check(
                COLLECTOR,
                "3m",
                firing=mode in incomplete | {"stale"},
            ),
            _check(BLOG, "3m", firing=False),
        ],
    }


@pytest.mark.skipif(
    not shutil.which("helm") or not shutil.which("promtool"),
    reason="Native Helm/promtool required",
)
def test_collector_scope(tmp_path: Path) -> None:
    rendered = subprocess.check_output(
        [
            "helm",
            "template",
            "monitoring",
            str(CHART),
            "-f",
            str(CHART / "alert-graphs.values.yaml"),
            "-s",
            "templates/service-probe-rules.yaml",
        ],
        text=True,
    )
    targets = [
        row["id"]
        for row in yaml.safe_load((CHART / "values.yaml").read_text())["serviceProbes"]["targets"]
    ]
    assert "blog" in targets
    (tmp_path / "rules.yaml").write_text(yaml.safe_dump(yaml.safe_load(rendered)["spec"]))
    rules = yaml.safe_load(rendered)["spec"]["groups"][0]["rules"]
    expr = next(rule["expr"] for rule in rules if rule.get("alert") == COLLECTOR)
    cases = [
        _scenario(mode, targets, expr)
        for mode in (
            "healthy",
            "fanout",
            "endpoint",
            "missing",
            "substitution",
            "stale",
            "empty",
            "rollout",
            "rollout_short",
            "exporter_missing",
        )
    ]
    cases.append(
        {
            "name": "no telemetry",
            "promql_expr_test": [
                {
                    "expr": expr,
                    "eval_time": "2m",
                    "exp_samples": [{"labels": "{}", "value": 0}],
                },
                _check(COLLECTOR, "2m", firing=True),
                _check(BLOG, "2m", firing=False),
            ],
        }
    )
    (tmp_path / "test.yaml").write_text(
        yaml.safe_dump({"rule_files": ["rules.yaml"], "evaluation_interval": "30s", "tests": cases})
    )
    subprocess.run(["promtool", "test", "rules", "test.yaml"], cwd=tmp_path, check=True)


@pytest.mark.skipif(not shutil.which("helm"), reason="Native Helm required")
def test_scrape_identity() -> None:
    rendered = subprocess.check_output(
        [
            "helm",
            "template",
            "monitoring",
            str(CHART),
            "-s",
            "templates/service-probes.yaml",
        ],
        text=True,
    )
    documents = [doc for doc in yaml.safe_load_all(rendered) if doc]
    deployments = [doc for doc in documents if doc["kind"] == "Deployment"]
    monitors = [doc for doc in documents if doc["kind"] == "ServiceMonitor"]
    assert len(deployments) == len(monitors) == 1
    assert deployments[0]["spec"]["replicas"] == 2
    pod = deployments[0]["spec"]["template"]["spec"]
    assert pod["dnsPolicy"] == "ClusterFirst"
    assert pod["dnsConfig"] == {"options": [{"name": "ndots", "value": "4"}]}
    assert deployments[0]["spec"]["strategy"]["rollingUpdate"] == {
        "maxUnavailable": 0,
        "maxSurge": 1,
    }
    monitor = monitors[0]
    endpoints = monitor["spec"]["endpoints"]
    jobs = set()
    targets = yaml.safe_load((CHART / "values.yaml").read_text())["serviceProbes"]["targets"]
    ids = []
    for endpoint in endpoints:
        labels = {row["targetLabel"]: row for row in endpoint["relabelings"]}
        jobs.add(labels["job"]["replacement"])
        if labels["job"]["replacement"] == "service-probes":
            service = labels["service_id"]["replacement"]
            ids.append(service)
            (target,) = endpoint["params"]["target"]
            host = urlsplit(target if "://" in target else "//" + target).hostname
            assert host is not None
            if service in {"edge-home", "edge-moscow", "edge-vps"}:
                assert str(IPv4Address(host)) == host
            elif service == "lms":
                assert host == "lms.alchemmist.xyz"
            else:
                assert host.endswith(".svc.cluster.local")
                assert host.count(".") == int(pod["dnsConfig"]["options"][0]["value"])
        assert labels["pod"]["sourceLabels"] == ["__meta_kubernetes_pod_name"]
    assert sorted(ids) == sorted({row["id"] for row in targets})
    assert jobs == {"service-probes", "service-probes-exporter"}
