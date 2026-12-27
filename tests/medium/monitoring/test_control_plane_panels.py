"""Exercise the dashboard queries against a synthetic leader and API counters."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
CHART = ROOT / "charts/monitoring-k3s"
PROMTOOL = os.environ.get("PROMTOOL") or shutil.which("promtool")


def queries() -> dict[int, str]:
    dashboard = json.loads((CHART / "dashboards/nodes.json").read_text())
    return {
        p["id"]: p["targets"][0]["expr"] for p in dashboard["panels"] if p["id"] in range(241, 250)
    }


def test_rendered_cluster_panels() -> None:
    rendered = subprocess.check_output(
        [
            "helm",
            "template",
            "monitoring",
            str(CHART),
            "--show-only",
            "templates/socrat-dashboard.yaml",
        ],
        text=True,
    )
    (nodes,) = [
        d for d in yaml.safe_load_all(rendered) if d["metadata"]["name"] == "socrat-nodes-dashboard"
    ]
    panels = json.loads(nodes["data"]["socrat-nodes.json"])["panels"]
    assert len({p["id"] for p in panels}) == len(panels)
    assert [p["id"] for p in panels[-10:]] == list(range(240, 250))
    expected = queries()
    for panel in panels[-9:]:
        expr = panel["targets"][0]["expr"]
        assert expr == expected[panel["id"]]
        assert "$node" not in expr and "vector(0)" not in expr
        assert panel["fieldConfig"]["defaults"]["custom"]["spanNulls"] is False


@pytest.mark.skipif(not PROMTOOL, reason="promtool required for query execution")
def test_query_results(tmp_path: Path) -> None:
    assert PROMTOOL
    voter = '{job="kube-etcd",node="socrat-0"}'
    api = '{job="apiserver",instance="a"}'
    data = {
        "etcd_server_is_leader" + voter: "1x4",
        "etcd_server_is_leader" + voter.replace("socrat-0", "socrat-1"): "1x4",
        "etcd_server_is_leader" + voter.replace("socrat-0", "socrat-2"): "1 _ _ _ _",
        "etcd_server_proposals_pending" + voter: "0 2 43 2 0",
        "etcd_server_slow_read_indexes_total" + voter: "0+30x4",
        "process_start_time_seconds" + api: "30x4",
    }
    for instance, up in [("a", "1x4"), ("missing", "1 _ _ _ _"), ("down", "0x4"), ("idle", "1x4")]:
        labels = api.replace('"a"', f'"{instance}"')
        data["up" + labels] = up
        for op, total, count in [("get", 3, 30), ("put", 27, 90)]:
            operation = labels[:-1] + f',operation="{op}"}}'
            data["etcd_request_duration_seconds_count" + operation] = (
                "0x5" if instance == "idle" else f"0+{count}x4"
            )
            data["etcd_request_duration_seconds_sum" + operation] = (
                "0x5" if instance == "idle" else f"0+{total}x4"
            )
    for instance in ("a", "down", "missing"):
        prefix = f'job="apiserver",instance="{instance}"'
        for resource, operation, threshold, values in [
            ("configmaps", "list", "10", "0+2x4"),
            ("secrets", "list", "10", "0 2 _ 6 8"),
            ("leases", "update", "1", "0+3x4"),
            ("leases", "get", "1", "0+4x4"),
            ("leases", "list", "1", "0+2x4"),
            ("pods", "list", "10", "0+2x4"),
        ]:
            labels = f'{prefix},resource="{resource}",operation="{operation}"'
            for le, samples in [("+Inf", "0+4x4"), (threshold, values)]:
                data[f'etcd_request_duration_seconds_bucket{{{labels},le="{le}"}}'] = samples
        for status in ("success", "failure"):
            data[
                f'apiserver_storage_consistency_checks_total{{{prefix},resource="configmaps",status="{status}"}}'
            ] = "0+1x4"
    expected = {
        241: [("etcd_server_is_leader" + voter, 1)],
        242: [('{instance="a"}', 250)],
        243: [('{instance="a"}', 4), ('{instance="idle"}', 0)],
        244: [(voter, 43)],
        245: [(voter, 1)],
        246: [(api, 90)],
        247: [('{instance="a",resource="configmaps"}', 8)],
        248: [
            (f'{{instance="a",resource="configmaps",status="{status}"}}', 4)
            for status in ("success", "failure")
        ],
        249: [('{instance="a",operation="get"}', 0), ('{instance="a",operation="update"}', 4)],
    }
    rules = {
        "fuzzy_compare": True,
        "rule_files": [],
        "evaluation_interval": "30s",
        "tests": [
            {
                "interval": "30s",
                "input_series": [{"series": k, "values": v} for k, v in data.items()],
                "promql_expr_test": [
                    {
                        "expr": expr,
                        "eval_time": "2m",
                        "exp_samples": [
                            {"labels": labels, "value": value} for labels, value in expected[number]
                        ],
                    }
                    for number, expr in queries().items()
                ],
            }
        ],
    }
    path = tmp_path / "control-plane.yml"
    path.write_text(json.dumps(rules))
    subprocess.run([PROMTOOL, "test", "rules", str(path)], check=True)
