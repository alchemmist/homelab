#!/usr/bin/env python3
"""One route-aggregated TV timeline; preserve owner deletions/layout and Argo bottom boundary."""

import copy
import json
import runpy
from pathlib import Path
from typing import cast

SOURCE = Path(__file__).resolve().parents[1] / "charts/monitoring-k3s/dashboards/traffic-light.json"
IDS = {937, 938}
MODELS_PANEL_ID = 938
RETIRED_PANEL_ID = 937
GRID_COLUMNS = 24


def build(source: dict[str, object] | None = None) -> dict[str, object]:
    """Retarget the reviewed models timeline while preserving owner layout."""
    d = copy.deepcopy(source if source is not None else json.loads(SOURCE.read_text()))
    panels_json = cast("list[dict[str, object]]", d["panels"])
    owner = {cast("int", p["id"]): p for p in panels_json}
    argo = cast("dict[str, int]", owner[909]["gridPos"])
    bottom = argo["y"] + argo["h"]
    panel = owner[MODELS_PANEL_ID]
    panel["title"] = ""
    panel.pop("description", None)
    target = cast("dict[str, object]", cast("list[object]", panel["targets"])[0])
    target.update(
        expr=(
            "sum by (requested_model) (label_replace(increase(litellm_requests_metric_total{"
            'job="litellm",requested_model!="",requested_model!="None",'
            'api_key_alias!~"venice-acceptance-.*"}[1m]), '
            '"requested_model", "v-deepseek-uc", "requested_model", "^venice-deepseek$"))'
        ),
        legendFormat="{{requested_model}}",
    )
    field_config = cast("dict[str, object]", panel["fieldConfig"])
    cast("dict[str, object]", field_config["defaults"])["color"] = {
        "mode": "palette-classic-by-name"
    }
    colors = {
        "muse-auto": "#FFB357",
        "muse-turbo": "#B877D9",
        "muse-glimmer-1.5-30b": "#73BF69",
        "v-deepseek-uc": "#5794F2",
    }
    field_config["overrides"] = [
        {
            "matcher": {"id": "byName", "options": name},
            "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": color}}],
        }
        for name, color in colors.items()
    ]
    options = cast("dict[str, object]", panel["options"])
    cast("dict[str, object]", options["legend"])["showLegend"] = False
    d["panels"] = [p for p in panels_json if p["id"] != RETIRED_PANEL_ID]
    occupied: set[tuple[int, int]] = set()
    for p in cast("list[dict[str, object]]", d["panels"]):
        g = cast("dict[str, int]", p["gridPos"])
        cells = {
            (x, y) for x in range(g["x"], g["x"] + g["w"]) for y in range(g["y"], g["y"] + g["h"])
        }
        if cells & occupied or not (
            0 <= g["x"] < g["x"] + g["w"] <= GRID_COLUMNS
            and 0 <= g["y"] < g["y"] + g["h"] <= bottom
        ):
            message = "Overlap or Argo bottom boundary exceeded; preserve owner layout and stop"
            raise ValueError(message)
        occupied |= cells
    return d


def write(d: dict[str, object]) -> None:
    """Recompact the models widget and owned widgets over the dashboard file.

    Existing owned-widget compaction and the actual ConfigMap size
    budget are preserved.
    """
    quality = runpy.run_path(str(SOURCE.parents[3] / "scripts/build-traffic-light-quality.py"))
    quality["write"](d)
    text = SOURCE.read_text()
    for p in cast("list[dict[str, object]]", d["panels"]):
        if p["id"] not in IDS | {21, 22, 23, 909, 939}:
            continue
        block = "\n".join(
            "    " + line for line in json.dumps(p, ensure_ascii=False, indent=2).splitlines()
        )
        if text.count(block) != 1:
            msg = "Owned widget block must appear exactly once in the dashboard text"
            raise ValueError(msg)
        text = text.replace(
            block, "    " + json.dumps(p, ensure_ascii=False, separators=(",", ":")), 1
        )
    SOURCE.write_text(text)


if __name__ == "__main__":
    write(build())
