"""Real PromQL tests: power warnings precede automatic sleep; missing voters stay visible."""

import copy
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True, kw_only=True)
class PowerSample:
    """Synthetic node power readings; missing telemetry is not a zero reading."""

    online: int = 1
    capacity: int = 88
    missing: bool = False


HEALTHY_POWER = PowerSample()


@pytest.mark.skipif(
    not shutil.which("helm") or not shutil.which("promtool"),
    reason="Native Helm/promtool required",
)
def test_power_and_quorum_with_native_promtool(tmp_path: Path) -> None:
    """Prove power warnings precede sleep and missing voters stay visible."""
    rendered = subprocess.check_output(
        ["helm", "template", "monitoring", str(ROOT / "charts/monitoring-k3s")],
        text=True,
    )
    resource = next(
        x
        for x in yaml.safe_load_all(rendered)
        if x and x.get("metadata", {}).get("name") == "socrat-control-plane-safety"
    )
    group = resource["spec"]["groups"][0]
    rules = {r["alert"]: r for r in group["rules"]}
    control_plane_rule_count = 5
    assert len(rules) == control_plane_rule_count
    assert rules["SocratControlPlaneOnBattery"]["for"] == "2m"
    assert rules["SocratControlPlaneBatteryLow"]["for"] == "2m"
    assert rules["SocratEtcdVoterHealthUnavailable"]["for"] == "1m"
    assert rules["SocratEtcdQuorumHealthUnproven"]["for"] == "30s"
    (tmp_path / "rules.yaml").write_text(yaml.safe_dump({"groups": [group]}))

    def fixture(
        name: str,
        *,
        power: PowerSample = HEALTHY_POWER,
        voters: int = 3,
        fire: tuple[str, ...] = (),
        stale: bool = False,
    ) -> dict[str, object]:
        """Build one promtool unit test around the rendered rules."""
        series: list[dict[str, str]] = (
            []
            if power.missing
            else [
                {
                    "series": 'node_power_supply_online{instance="node1:9100",power_supply="ACAD"}',
                    "values": f"{power.online}x20",
                },
                {
                    "series": (
                        'node_power_supply_capacity{instance="node1:9100",power_supply="BATT"}'
                    ),
                    "values": f"{power.capacity}x20",
                },
                {
                    "series": 'node_uname_info{instance="node1:9100",nodename="socrat-1"}',
                    "values": "1x20",
                },
            ]
        )
        voter_ids = (0, 2, 4)
        assert 0 <= voters <= len(voter_ids)
        assert not stale or voters == len(voter_ids), "staleness fixture requires the third voter"
        stale_values = "1 1 1 1 1 _ _ _ _ _ _"
        stale_voter = 4
        series.extend(
            {
                "series": f'etcd_server_has_leader{{job="kube-etcd",node="socrat-{n}"}}',
                "values": (stale_values if stale and n == stale_voter else "1x20"),
            }
            for n in voter_ids[:voters]
        )
        checks: list[dict[str, object]] = []
        for alert, rule in rules.items():
            expected: list[dict[str, object]] = []
            if alert in fire:
                labels = copy.deepcopy(rule["labels"])
                if "ControlPlane" in alert:
                    labels.update(instance="node1:9100", nodename="socrat-1", node="socrat-1")
                expected = [{"exp_labels": labels, "exp_annotations": rule["annotations"]}]
            checks.append({"eval_time": "5m", "alertname": alert, "exp_alerts": expected})
        return {
            "name": name,
            "interval": "30s",
            "input_series": series,
            "alert_rule_test": checks,
        }

    warning = "SocratEtcdVoterHealthUnavailable"
    critical = "SocratEtcdQuorumHealthUnproven"
    tests = [
        fixture("healthy"),
        fixture(
            "AC disconnected before battery critical",
            power=PowerSample(online=0),
            fire=("SocratControlPlaneOnBattery",),
        ),
        fixture(
            "weak charger/low battery still matters while AC online",
            power=PowerSample(capacity=15),
            fire=("SocratControlPlaneBatteryLow",),
        ),
        fixture("one voter missing removes failure margin", voters=2, fire=(warning,)),
        fixture("two voters missing", voters=1, fire=(warning, critical)),
        fixture(
            "no health telemetry must not look healthy",
            power=PowerSample(missing=True),
            voters=0,
            fire=(warning, critical),
        ),
        fixture(
            "stale third voter does not prove health",
            voters=3,
            stale=True,
            fire=(warning,),
        ),
    ]
    clustered = "SocratEtcdVoterStartsClustered"
    for name, peer, values, fires in (
        ("two starts despite recovered leader evidence", 4, "481x4", True),
        ("distinct starts on voters zero and two", 2, "481x4", True),
        ("two targets on one voter", 0, "481x4", False),
        ("API only node", 1, "481x4", False),
        ("API only node 5", 5, "481x4", False),
        ("worker node 3", 3, "481x4", False),
        ("future clock", 4, "601x4", False),
        ("outside window", 4, "300x4", False),
        ("stale start sample", 4, "481 _ _ _ _", False),
    ):
        starts = [
            {
                "series": (
                    'process_start_time_seconds{job="kube-etcd",'
                    f'node="socrat-{node}",instance="{instance}"}}'
                ),
                "values": "_x15 " + samples,
            }
            for node, instance, samples in ((0, "first", "480x4"), (peer, "second", values))
        ]
        tests.append(
            {
                "name": name,
                "interval": "30s",
                "input_series": starts
                + [
                    {
                        "series": f'etcd_server_has_leader{{job="kube-etcd",node="socrat-{node}"}}',
                        "values": "1x30",
                    }
                    for node in (0, 2, 4)
                ],
                "promql_expr_test": [
                    {
                        "expr": f'count(ALERTS{{alertname="{clustered}",alertstate="firing"}})',
                        "eval_time": "10m",
                        "exp_samples": [{"labels": "{}", "value": 1}] if fires else [],
                    }
                ],
            }
        )
    (tmp_path / "tests.yaml").write_text(
        yaml.safe_dump({"rule_files": ["rules.yaml"], "evaluation_interval": "30s", "tests": tests})
    )
    run = subprocess.run(
        ["promtool", "test", "rules", "tests.yaml"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr


def test_agent_native_compaction_keeps_durable_barrier() -> None:
    """Keep fsync and durable storage queueing in the native agent config."""
    agent = yaml.safe_load((ROOT / "deploy/monitoring/otel/agent.yaml").read_text())
    storage = agent["extensions"]["file_storage"]
    assert storage["fsync"] is True
    assert storage.get("recreate", False) is False
    assert storage["compaction"] == {
        "on_start": True,
        "on_rebound": True,
        "directory": "${env:OTEL_STORAGE_DIR}/agent-compaction",
    }
    assert agent["exporters"]["otlp/logs"]["sending_queue"]["storage"] == "file_storage"
    assert agent["exporters"]["otlp/logs"]["sending_queue"]["block_on_overflow"] is True
    assert "batch" not in agent["service"]["pipelines"]["logs"]["processors"]
