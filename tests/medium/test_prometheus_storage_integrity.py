"""Exercise the rendered TSDB alert across restarts and steady nonzero counters."""

import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_corruption_requires_recent_evidence(tmp_path: Path) -> None:
    """Detect repair before the first scrape and later damage without alerting forever."""
    rendered = subprocess.check_output(
        [
            "helm",
            "template",
            "monitoring",
            str(ROOT / "charts/monitoring-k3s"),
            "-s",
            "templates/prometheus-integrity.yaml",
        ],
        text=True,
    )
    matches = [
        doc
        for doc in yaml.safe_load_all(rendered)
        if doc
        and doc["kind"] == "PrometheusRule"
        and doc["metadata"]["name"] == "socrat-prometheus-storage-integrity"
    ]
    assert len(matches) == 1, (
        f"Expected one storage-integrity PrometheusRule, found {len(matches)}"
    )
    rules = matches[0]["spec"]
    alert = "SocratPrometheusTsdbCorruptionObserved"
    alerts = [
        r for group in rules["groups"] for r in group["rules"] if r["alert"] == alert
    ]
    assert len(alerts) == 1, f"Expected one {alert}, found {len(alerts)}"
    rule = alerts[0]
    (tmp_path / "rules.yaml").write_text(yaml.safe_dump(rules))
    labels = '{job="kube-prometheus-stack-prometheus",instance="primary"}'
    inputs = [
        {"series": name + labels, "values": values}
        for name, values in (
            ("prometheus_tsdb_mmap_chunk_corruptions_total", "1+0x40"),
            ("prometheus_tsdb_wal_corruptions_total", "0+0x19 1+0x20"),
            ("process_start_time_seconds", "0+0x40"),
        )
    ]
    firing = [
        {
            "exp_labels": {"severity": "critical", "instance": "primary"},
            "exp_annotations": rule["annotations"],
        }
    ]
    tests = [
        {"eval_time": time, "alertname": alert, "exp_alerts": expected}
        for time, expected in (
            ("2m", firing),
            ("15m", []),
            ("21m", firing),
            ("40m", []),
        )
    ]
    path = tmp_path / "test.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "rule_files": ["rules.yaml"],
                "evaluation_interval": "1m",
                "tests": [
                    {"interval": "1m", "input_series": inputs, "alert_rule_test": tests}
                ],
            }
        )
    )
    subprocess.run(["promtool", "test", "rules", str(path)], cwd=tmp_path, check=True)
