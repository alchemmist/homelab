"""Run the incident runbook queries against synthetic API histograms."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

DOC = Path(__file__).resolve().parents[2] / "docs/platform/kubernetes/etcd-request-tails.md"
PROMTOOL = shutil.which("promtool")


def test_queries(tmp_path: Path) -> None:
    slow, leases, missing = re.findall(r"```promql\n(.*?)\n```", DOC.read_text(), re.DOTALL)
    if PROMTOOL is None:
        pytest.skip("promtool not installed")
    series = []
    for instance, resource, operation, total, le_one, le_ten in [
        ("a", "configmaps", "list", 30, 15, 20),
        ("a", "leases", "get", 30, 28, 30),
        ("a", "leases", "update", 20, 20, 20),
        ("b", "leases", "get", 20, None, 20),
    ]:
        for le, step in [("+Inf", total), ("1", le_one), ("10", le_ten)]:
            if step is None:
                continue
            metric = (
                'etcd_request_duration_seconds_bucket{job="apiserver",'
                f'instance="{instance}",resource="{resource}",operation="{operation}",le="{le}"}}'
            )
            series.append({"series": metric, "values": f"0+{step}x60"})
    cases = [
        (slow, [('{instance="a",operation="list",resource="configmaps"}', 600)]),
        (
            leases,
            [('{instance="a",operation="get"}', 120), ('{instance="a",operation="update"}', 0)],
        ),
        (
            missing,
            [('{instance="b",job="apiserver",operation="get",resource="leases",le="+Inf"}', 60)],
        ),
    ]
    tests = [
        {
            "expr": query,
            "eval_time": "1h",
            "exp_samples": [{"labels": labels, "value": value} for labels, value in expected],
        }
        for query, expected in cases
    ]
    path = tmp_path / "tails.yml"
    path.write_text(
        json.dumps(
            {
                "rule_files": [],
                "fuzzy_compare": True,
                "tests": [{"interval": "1m", "input_series": series, "promql_expr_test": tests}],
            }
        )
    )
    subprocess.run([PROMTOOL, "test", "rules", str(path)], check=True)
