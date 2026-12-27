"""Check voter PSI warning timing, scope and scrape gaps with native PromQL."""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
HIGH = "1000+36x25"
FRESH = "1x25"


@pytest.mark.skipif(
    not shutil.which("helm") or not shutil.which("promtool"),
    reason="Native Helm/promtool required",
)
def test_voter_memory_stalls(tmp_path: Path) -> None:
    rendered = subprocess.check_output(
        ["helm", "template", "monitoring", str(ROOT / "charts/monitoring-k3s")],
        text=True,
    )
    spec = next(
        doc["spec"]
        for doc in yaml.safe_load_all(rendered)
        if doc and doc.get("metadata", {}).get("name") == "socrat-voter-pressure"
    )
    (tmp_path / "rules.yaml").write_text(yaml.safe_dump(spec))
    rule = spec["groups"][0]["rules"][0]
    assert rule["alert"] == "SocratEtcdVoterMemoryStalls"
    assert rule["for"] == "2m"
    assert rule["keep_firing_for"] == "15m"

    def scenario(
        name: str, node: int, firing: set[int], psi: str = HIGH, identity: str = FRESH
    ) -> dict[str, object]:
        """Use separate scrape instances so cross-host attribution would fail."""
        host = f"socrat-{node}"
        other = 0 if node == 4 else 4
        series = [
            {
                "series": "node_pressure_memory_stalled_seconds_total"
                '{job="node-exporter",instance="a"}',
                "values": psi,
            },
            {
                "series": f'node_uname_info{{job="node-exporter",instance="a",nodename="{host}"}}',
                "values": identity,
            },
            {
                "series": f'node_uname_info{{job="node-exporter",instance="b",nodename="socrat-{other}"}}',
                "values": FRESH,
            },
        ]
        expected = {
            "exp_labels": {"node": host, "severity": "warning"},
            "exp_annotations": rule["annotations"],
        }
        return {
            "name": name,
            "interval": "1m",
            "input_series": series,
            "promql_expr_test": [
                {
                    "expr": 'ALERTS{alertname="SocratEtcdVoterMemoryStalls",alertstate="pending"}',
                    "eval_time": "2m",
                    "exp_samples": [
                        {
                            "labels": f'ALERTS{{alertname="SocratEtcdVoterMemoryStalls",alertstate="pending",node="{host}",severity="warning"}}',
                            "value": 1,
                        }
                    ]
                    if 3 in firing or name.startswith("old ")
                    else [],
                }
            ],
            "alert_rule_test": [
                {
                    "eval_time": f"{minute}m",
                    "alertname": rule["alert"],
                    "exp_alerts": [expected] if minute in firing else [],
                }
                for minute in (2, 3, 6, 12, 20, 21, 22)
            ],
        }

    tests = [
        *(
            scenario(f"voter {node}", node, {3, 6, 12, 20, 21, 22})
            for node in (0, 2, 4)
        ),
        scenario("non-voter API", 1, set()),
        scenario(
            "five seconds stalled per minute is below threshold", 2, set(), psi="0+5x25"
        ),
        scenario(
            "seven seconds stalled per minute exceeds threshold",
            2,
            {6, 12, 20, 21, 22},
            psi="1000+7x25",
        ),
        scenario("old PSI cannot finish pending", 2, set(), psi="1000 1036 _x23"),
        scenario("old identity cannot finish pending", 2, set(), identity="1 1 _x23"),
        scenario("identity loss after firing", 2, {3, 6, 12, 20}, identity="1x4 _x20"),
        scenario(
            "both scrapes lost",
            2,
            {3, 6, 12, 20},
            psi="1000+36x4 _x20",
            identity="1x4 _x20",
        ),
        scenario(
            "hold then expire on scrape loss", 2, {3, 6, 12, 20}, psi="1000+36x4 _x20"
        ),
    ]
    (tmp_path / "tests.yaml").write_text(
        yaml.safe_dump(
            {"rule_files": ["rules.yaml"], "evaluation_interval": "1m", "tests": tests}
        )
    )
    subprocess.run(
        ["promtool", "test", "rules", "tests.yaml"], cwd=tmp_path, check=True
    )
