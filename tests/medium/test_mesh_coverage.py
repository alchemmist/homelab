"""Exercise the rendered mesh coverage alert with real PromQL."""

import shutil
import subprocess
from itertools import permutations
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
ALERT = "SocratWireGuardMeshProbesIncomplete"


def _path(source: int, target: int) -> str:
    return f'socrat_wg_mesh_reachable{{source="socrat-{source}",target="socrat-{target}"}}'


def _clock(source: int) -> str:
    return f'socrat_wg_mesh_checked_seconds{{source="socrat-{source}"}}'


@pytest.mark.skipif(
    not shutil.which("helm") or not shutil.which("promtool"), reason="Native Helm/promtool required"
)
def test_exact_mesh_coverage(tmp_path: Path) -> None:
    rendered = subprocess.check_output(
        ["helm", "template", "monitoring", str(ROOT / "charts/monitoring-k3s")], text=True
    )
    spec = next(
        doc["spec"]
        for doc in yaml.safe_load_all(rendered)
        if doc and doc.get("metadata", {}).get("name") == "socrat-wg-mesh"
    )
    (tmp_path / "rules.yaml").write_text(yaml.safe_dump(spec))
    rule = next(r for r in spec["groups"][0]["rules"] if r["alert"] == ALERT)
    expected = {"exp_labels": {"severity": "warning"}, "exp_annotations": rule["annotations"]}
    complete = {_path(i, j): "1+0x5" for i, j in permutations(range(6), 2)}
    complete.update({_clock(i): "0+60x5" for i in range(6)})
    missing = complete.copy()
    del missing[_path(0, 2)]
    cases = {
        "complete": (complete, False),
        "observed failure": ({**complete, _path(0, 2): "0+0x5"}, False),
        "missing reverse": (missing, True),
        "self substitution": ({**missing, _path(0, 0): "1+0x5"}, True),
        "foreign target": ({**missing, _path(0, 6): "1+0x5"}, True),
        "foreign source": ({**missing, _path(6, 2): "1+0x5"}, True),
        "stale source with substitute": (
            {**complete, _clock(2): "0+0x5", _clock(6): "0+60x5"},
            True,
        ),
        "empty": ({}, True),
    }
    tests = [
        {
            "name": name,
            "interval": "1m",
            "input_series": [{"series": key, "values": value} for key, value in data.items()],
            "alert_rule_test": [
                {"eval_time": "5m", "alertname": ALERT, "exp_alerts": [expected] if fires else []}
            ],
        }
        for name, (data, fires) in cases.items()
    ]
    (tmp_path / "tests.yaml").write_text(
        yaml.safe_dump({"rule_files": ["rules.yaml"], "evaluation_interval": "1m", "tests": tests})
    )
    subprocess.run(["promtool", "test", "rules", "tests.yaml"], cwd=tmp_path, check=True)
