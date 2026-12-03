"""Apply human-readable alert descriptions to Grafana dashboards."""

import json
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import cast

type _Doc = dict[str, object]
type _Dict = dict[str, object]

PANEL_UNITS = {
    "3e97d1d02672cdd0861f4c97c64f89b2": {9: "pps", 12: "short"},
    "fac67cfbe174d3ef53eb473d73d9212f": {9: "pps", 12: "short"},
    "6be0s85Mk": {4: "s"},
    "vkQ0UHxik": {22: "short"},
}
READINESS_SUBJECTS = {
    "KubePodNotReady": "Pod {{ $labels.namespace }}/{{ $labels.pod }}",
    "KubeNodeNotReady": "Node {{ $labels.node }}",
}


def apply_alert_descriptions(resource: object) -> None:
    """Attach readiness summaries and descriptions to Prometheus alert rules."""
    if not isinstance(resource, dict) or resource.get("kind") != "PrometheusRule":
        return
    spec = cast("_Dict", resource.get("spec", {}))
    for item in cast("list[object]", spec.get("groups", [])):
        group = cast("_Dict", item)
        for element in cast("list[object]", group.get("rules", [])):
            rule = cast("_Dict", element)
            subject = READINESS_SUBJECTS.get(cast("str", rule.get("alert")))
            if subject:
                annotations = cast("_Dict", rule.setdefault("annotations", {}))
                annotations["summary"] = subject.split()[0] + " is not ready."
                annotations["description"] = (
                    subject
                    + " is not Ready. The alert becomes Firing after "
                    + str(rule.get("for", "0s"))
                    + " in this state."
                )


@lru_cache(maxsize=1)
def load_descriptions() -> dict[str, object]:
    """Merge every dashboard-descriptions JSON file into one catalog."""
    descriptions: dict[str, object] = {}
    for path in sorted(Path(__file__).with_name("dashboard-descriptions").glob("*.json")):
        entries = cast("dict[str, object]", json.loads(path.read_text()))
        overlap = descriptions.keys() & entries.keys()
        if overlap:
            message = "Duplicate dashboard descriptions: " + ", ".join(sorted(overlap))
            raise ValueError(message)
        descriptions.update(entries)
    return descriptions


def panels(dashboard: _Doc) -> Iterator[_Doc]:
    """Yield every non-row, non-text panel, recursing into nested panels."""
    for item in cast("list[object]", dashboard.get("panels", [])):
        panel = cast("_Doc", item)
        if panel.get("type") not in {"row", "text"}:
            yield panel
        yield from panels(panel)


def apply_descriptions(dashboard: _Doc, descriptions: dict[str, object] | None = None) -> None:
    """Set each panel's description (and unit when mapped) from the catalog."""
    catalog = load_descriptions() if descriptions is None else descriptions
    uid = cast("str", dashboard["uid"])
    entries = cast("_Dict", catalog.get(uid, {}))
    for panel in panels(dashboard):
        description = entries.get(str(panel["id"]))
        if not isinstance(description, str) or not description.strip():
            message = f"Missing description for dashboard {uid}, panel {panel['id']}"
            raise ValueError(message)
        panel["description"] = description
        unit = PANEL_UNITS.get(uid, {}).get(cast("int", panel["id"]))
        if unit:
            field_config = cast("_Dict", panel.setdefault("fieldConfig", {}))
            cast("_Dict", field_config.setdefault("defaults", {}))["unit"] = unit
