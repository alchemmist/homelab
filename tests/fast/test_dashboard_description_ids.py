"""Compare numeric Grafana panel IDs with string keys from the stored JSON catalog."""

import json
import runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_catalog_ids_include_nested_panels_but_not_layout_nodes() -> None:
    audit = runpy.run_path(str(ROOT / "scripts/check-dashboard-descriptions.py"))
    dashboard = {
        "panels": [
            {
                "id": 1,
                "type": "row",
                "panels": [{"id": 2, "type": "stat", "description": "nested"}],
            },
            {"id": 3, "type": "text"},
            {"id": 4, "type": "timeseries", "description": "top"},
        ]
    }
    assert audit["panel_descriptions"](dashboard) == json.loads('{"2":"nested","4":"top"}')
