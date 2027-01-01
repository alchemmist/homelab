"""Exercise the rendered Muse and polling queue exceptions with Prometheus."""

import json
import subprocess
from pathlib import Path

import yaml


def test_observation_contracts(tmp_path: Path) -> None:
    """An auth challenge or empty consumer list is not sufficient evidence of health."""
    rendered = subprocess.check_output(
        [
            "helm",
            "template",
            "monitoring",
            "charts/monitoring-k3s",
            "-s",
            "templates/service-probe-rules.yaml",
        ],
        text=True,
    )
    groups = yaml.safe_load(rendered)["spec"]["groups"]
    definitions = json.loads(Path("charts/rabbitmq-platform/files/alerts.json").read_text())
    queue = next(item for item in definitions if item["name"] == "QueueWithoutConsumers")
    groups.append(
        {
            "name": "test.queue",
            "rules": [
                {
                    "alert": "QueueWithoutConsumers",
                    "expr": queue["expr"].replace("TIER", "common"),
                    "for": queue["duration"],
                }
            ],
        }
    )
    (tmp_path / "rules.yml").write_text(yaml.safe_dump({"groups": groups}))
    scenarios = []
    for code, ready, scrape, replica, expected in [
        (401, "1x10", "1x10", "muse-a", 0),
        (401, "0x10", "1x10", "muse-a", 1),
        (401, "1x10", "0x10", "muse-a", 1),
        (401, "1x10", "1x10", "muse-b", 1),
        (401, "1x10", "1 _x9", "muse-a", 1),
        (503, "1x10", "1x10", "muse-a", 1),
    ]:
        labels = '{job="service-probes",service_id="vllm",pod="exporter"}'
        inputs = {
            "probe_success" + labels: "0x10",
            "probe_http_status_code" + labels: f"{code}x10",
            "up" + labels: "1x10",
            'up{job="muse",namespace="llm",container="admission",pod="muse-a"}': scrape,
            (
                f'kube_pod_status_ready{{job="kube-state-metrics",namespace="llm",'
                f'condition="true",pod="{replica}"}}'
            ): ready,
        }
        scenarios.append(
            {
                "interval": "30s",
                "input_series": [{"series": key, "values": value} for key, value in inputs.items()],
                "promql_expr_test": [
                    {
                        "expr": (
                            'count(ALERTS{alertname="SocratServiceVllmUnavailable",'
                            'alertstate="firing"}) or vector(0)'
                        ),
                        "eval_time": "5m",
                        "exp_samples": [{"labels": "{}", "value": expected}],
                    }
                ],
            }
        )
    for vhost, queue_name, ack, expected in [
        ("bot-spi", "results", "0+1x20", 0),
        ("bot-spi", "results", "0x20", 1),
        ("bot-spi", "results", None, 1),
        ("bot-spi", "work", "0+1x20", 1),
        ("other", "results", "0+1x20", 1),
    ]:
        labels = f'{{vhost="{vhost}",queue="{queue_name}",rabbitmq_tier="common"}}'
        series = [
            {"series": "socrat_rabbitmq_consumers" + labels, "values": "0x20"},
            {"series": "socrat_rabbitmq_messages_ready" + labels, "values": "1x20"},
        ]
        if ack:
            series.append({"series": "socrat_rabbitmq_ack_total" + labels, "values": ack})
        scenarios.append(
            {
                "interval": "1m",
                "input_series": series,
                "promql_expr_test": [
                    {
                        "expr": (
                            'count(ALERTS{alertname="QueueWithoutConsumers",'
                            'alertstate="firing"}) or vector(0)'
                        ),
                        "eval_time": "15m",
                        "exp_samples": [{"labels": "{}", "value": expected}],
                    }
                ],
            }
        )
    (tmp_path / "cases.yml").write_text(
        yaml.safe_dump(
            {"rule_files": ["rules.yml"], "evaluation_interval": "30s", "tests": scenarios}
        )
    )
    subprocess.run(["promtool", "test", "rules", "cases.yml"], cwd=tmp_path, check=True)
