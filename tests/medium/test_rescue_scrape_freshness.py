"""Run the manual rescue diagnostic against synthetic series only."""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml


@pytest.mark.skipif(not shutil.which("promtool"), reason="Native promtool required")
def test_rescue_freshness(tmp_path: Path) -> None:
    """Fresh failure differs from stale, missing, or ambiguous targets."""
    doc = Path(__file__).resolve().parents[2] / "docs/platform/metrics-rescue.md"
    expr = (
        doc.read_text()
        .split("### Distinguish scrape failure")[1]
        .split("```promql")[1]
        .split("```")[0]
    )
    series = 'up{job="rescue-vpn-source",instance="fixture"}'
    tests = []
    for values, expected in [
        ("1 1 1 1", 1),
        ("1 1 1 0", 0),
        ("1 _ _ _", None),
        ("1 1 stale _", None),
        ("", None),
        ("duplicate", None),
    ]:
        rows = [{"series": series, "values": values}] if values else []
        if values == "duplicate":
            rows = [
                {"series": series.replace("fixture", name), "values": "1 1 1 1"}
                for name in ("a", "b")
            ]
        samples = [] if expected is None else [{"labels": series, "value": expected}]
        tests.append(
            {
                "interval": "5s",
                "input_series": rows,
                "promql_expr_test": [{"expr": expr, "eval_time": "15s", "exp_samples": samples}],
            }
        )
    path = tmp_path / "freshness.yml"
    path.write_text(yaml.safe_dump({"evaluation_interval": "5s", "tests": tests}))
    subprocess.run(["promtool", "test", "rules", str(path)], check=True, timeout=15)
