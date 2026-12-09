#!/usr/bin/env python3

"""Relabel node series in the Rancher Grafana dashboards.

NODE_DETAIL_CPU_PANEL_ID is the panel on the node detail dashboard
that gets the avg() wrapper; GRAFANA_FOLDER is the Grafana sidecar
folder label, recorded as an annotation on retained ConfigMaps.
"""

import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Iterator

import yaml
from dashboard_descriptions import apply_descriptions

DASHBOARD_UID = "rancher-cluster-nodes-1"
RANCHER_DASHBOARD_UIDS = {
    "rancher-cluster-1",
    "rancher-cluster-nodes-1",
    "rancher-etcd-1",
    "rancher-etcd-nodes-1",
    "rancher-k8s-components-1",
    "rancher-k8s-components-nodes-1",
    "rancher-node-1",
    "rancher-node-detail-1",
    "rancher-pod-1",
    "rancher-pod-containers-1",
    "rancher-workload-1",
    "rancher-workload-pods-1",
}
NODE_NAMES = 'max by (instance, nodename) (node_uname_info{job="node-exporter"})'

NODE_DASHBOARD_UIDS = {"rancher-node-1", "rancher-node-detail-1"}
NODE_DETAIL_CPU_PANEL_ID = 4
NODE_SELECTOR_QUERY = "query_result(" + NODE_NAMES + ")"
EXPORTER_QUERY = (
    'query_result(label_replace(node_uname_info{job="node-exporter"}, '
    '"node_ip", "$1", "instance", "(.+):[0-9]+") and on (node_ip) '
    'label_replace(label_replace(vector(1), "node_ip", "$instance", "", ""), '
    '"node_ip", "$1", "node_ip", "(.+):[0-9]+"))'
)

CPU_TEMPERATURE_PANEL_ID = 1001
CPU_TEMPERATURE_BASE = (
    "(avg by (instance, chip, sensor) "
    '(node_hwmon_temp_celsius{job="node-exporter",instance="$exporter_instance"}) '
    "* on (instance, chip) group_left (chip_name) "
    "max by (instance, chip, chip_name) "
    '(node_hwmon_chip_names{job="node-exporter",chip_name=~"coretemp|k10temp|zenpower"}))'
)
CPU_SENSOR_LABELS = (
    'max by (instance, chip, sensor, label) (node_hwmon_sensor_label{job="node-exporter"})'
)
CPU_TEMPERATURE_QUERY = (
    "("
    + CPU_TEMPERATURE_BASE
    + " * on (instance, chip, sensor) group_left (label) "
    + CPU_SENSOR_LABELS
    + ") or label_replace(("
    + CPU_TEMPERATURE_BASE
    + " unless on (instance, chip, sensor) "
    + CPU_SENSOR_LABELS
    + '), "label", "$1", "sensor", "(.+)")'
)
CPU_TEMPERATURE_DESCRIPTION = (
    "Individual core and package/control temperatures where hardware exposes them. "
    "AMD systems may provide only shared CPU sensors. VPS hosts usually expose no "
    "sensors. Missing data does not mean 0 °C. GPU and disk sensors are excluded."
)
GRAFANA_FOLDER = str(Path("/") / "tmp" / "dashboards" / "Rancher")


def _g(value: object) -> "dict[str, object]":
    """Narrow one decoded JSON value to its mapping."""
    return cast("dict[str, object]", value)


def _l(value: object) -> "list[dict[str, object]]":
    """Narrow one decoded JSON value to its list of mappings."""
    return cast("list[dict[str, object]]", value)


def add_cpu_temperature(dashboard: "dict[str, object]") -> None:
    """Insert or refresh the CPU temperature panel on one dashboard."""
    panels_list = _l(dashboard["panels"])
    existing = next(
        (panel for panel in panels_list if panel["id"] == CPU_TEMPERATURE_PANEL_ID), None
    )
    position = (
        _g(existing["gridPos"])
        if existing
        else {
            "x": 0,
            "y": max(
                cast("int", _g(panel["gridPos"])["y"]) + cast("int", _g(panel["gridPos"])["h"])
                for panel in panels_list
            ),
            "w": 24,
            "h": 10,
        }
    )
    dashboard["panels"] = [
        panel for panel in panels_list if panel["id"] != CPU_TEMPERATURE_PANEL_ID
    ]
    _l(dashboard["panels"]).append(
        {
            "id": CPU_TEMPERATURE_PANEL_ID,
            "title": "CPU temperature",
            "description": CPU_TEMPERATURE_DESCRIPTION,
            "type": "timeseries",
            "gridPos": position,
            "datasource": {"type": "prometheus", "uid": "${datasource}"},
            "targets": [
                {
                    "refId": "A",
                    "expr": CPU_TEMPERATURE_QUERY,
                    "legendFormat": "{{chip_name}} · {{label}} · {{chip}}/{{sensor}}",
                    "range": True,
                }
            ],
            "fieldConfig": {
                "defaults": {
                    "unit": "celsius",
                    "decimals": 1,
                    "color": {"mode": "palette-classic"},
                    "custom": {
                        "drawStyle": "line",
                        "lineWidth": 1,
                        "fillOpacity": 0,
                        "showPoints": "never",
                        "spanNulls": False,
                    },
                },
                "overrides": [],
            },
            "options": {
                "legend": {
                    "displayMode": "table",
                    "placement": "right",
                    "calcs": ["lastNotNull", "max"],
                },
                "tooltip": {"mode": "multi", "sort": "desc"},
            },
        }
    )


def resolve_node_exporter(dashboard: "dict[str, object]") -> None:
    """Repoint instance variables and targets at node-exporter instances."""
    variables = _l(_g(dashboard.setdefault("templating", {})).setdefault("list", []))
    instance = next(variable for variable in variables if variable.get("name") == "instance")
    instance.update(
        {
            "label": "Node",
            "datasource": {"type": "prometheus", "uid": "${datasource}"},
            "query": {"query": NODE_SELECTOR_QUERY, "refId": "nodeNames"},
            "definition": NODE_SELECTOR_QUERY,
            "regex": '/instance="(?<value>[^"]+)".*nodename="(?<text>[^"]+)"/',
            "sort": 1,
            "options": [],
        }
    )
    variables[:] = [v for v in variables if v.get("name") != "exporter_instance"]
    variables.append(
        {
            "name": "exporter_instance",
            "label": "Exporter instance",
            "type": "query",
            "hide": 2,
            "datasource": {"type": "prometheus", "uid": "${datasource}"},
            "query": {"query": EXPORTER_QUERY, "refId": "nodeExporterInstance"},
            "definition": EXPORTER_QUERY,
            "regex": '/(?:^|[,{ ])instance="([^"]+)"/',
            "refresh": 1,
            "sort": 1,
            "multi": False,
            "includeAll": False,
            "options": [],
        }
    )
    for panel in panels(dashboard):
        for target in _l(panel.get("targets", [])):
            if "expr" in target:
                target["expr"] = cast("str", target["expr"]).replace(
                    "$instance", "$exporter_instance"
                )
                if (
                    dashboard["uid"] == "rancher-node-detail-1"
                    and panel.get("id") == NODE_DETAIL_CPU_PANEL_ID
                ):
                    target["expr"] = "avg(" + cast("str", target["expr"]).strip() + ")"


def panels(dashboard: "dict[str, object]") -> "Iterator[dict[str, object]]":
    """Yield every panel of a dashboard, rows and nested ones included."""
    for panel in _l(dashboard.get("panels", [])):
        yield panel
        yield from panels(panel)


def _pin_node_series(dashboard: "dict[str, object]") -> None:
    """Rewrite one pinned dashboard's targets to use nodename labels.

    Target expressions are plain PromQL strings stored next to the
    legend.
    """
    for panel in panels(dashboard):
        for target in _l(panel.get("targets", [])):
            legend = cast("str", target.get("legendFormat", ""))
            if "{{instance}}" not in legend:
                continue
            expression = cast("str", target["expr"])
            target["expr"] = (
                "(" + expression.strip() + ") * on (instance) group_left (nodename) " + NODE_NAMES
            )
            target["legendFormat"] = legend.replace("{{instance}}", "{{nodename}}")
        for override in _l(_g(panel.get("fieldConfig", {})).get("overrides", [])):
            matcher = _g(override.get("matcher", {}))
            if matcher.get("id") == "byName" and isinstance(matcher.get("options"), str):
                matcher["options"] = cast("str", matcher["options"]).replace(
                    "{{instance}}", "{{nodename}}"
                )


def _retitle_rancher(
    manifest: "dict[str, object]", name: str, dashboard: "dict[str, object]"
) -> None:
    """Strip the Rancher prefix from a retained dashboard's title."""
    dashboard["title"] = (
        cast("str", dashboard["title"]).removeprefix("Rancher / ").removeprefix("[Rancher] ")
    )
    _g(manifest["data"])[name] = json.dumps(dashboard, ensure_ascii=False, separators=(",", ":"))


def _process_dashboard(
    manifest: "dict[str, object]",
    name: str,
    dashboard: "dict[str, object]",
    found: "set[str]",
) -> "tuple[bool, str | None]":
    """Process one rancher dashboard entry and track retained UIDs."""
    uid = dashboard.get("uid")
    if not uid:
        return (False, None)
    if uid not in RANCHER_DASHBOARD_UIDS:
        del _g(manifest["data"])[name]
        return (True, None)
    found.add(uid)
    _retitle_rancher(manifest, name, dashboard)
    if uid in NODE_DASHBOARD_UIDS:
        resolve_node_exporter(dashboard)
        add_cpu_temperature(dashboard)
        _g(manifest["data"])[name] = json.dumps(
            dashboard, ensure_ascii=False, separators=(",", ":")
        )
    if uid != DASHBOARD_UID:
        apply_descriptions(dashboard)
        _g(manifest["data"])[name] = json.dumps(
            dashboard, ensure_ascii=False, separators=(",", ":")
        )
        return (False, uid)
    _pin_node_series(dashboard)
    apply_descriptions(dashboard)
    _g(manifest["data"])[name] = json.dumps(dashboard, ensure_ascii=False, separators=(",", ":"))
    return (False, uid)


def _process_manifest(
    manifest: "dict[str, object] | None", found: "set[str]"
) -> "tuple[bool, str | None]":
    """Fold dashboards inside one ConfigMap; return False to drop it entirely."""
    if not manifest or manifest.get("kind") != "ConfigMap":
        return (True, None)
    dashboard_uids: set[str] = set()
    removed_dashboard = False
    for name, content in list(_g(manifest.get("data", {})).items()):
        if not name.endswith(".json"):
            continue
        try:
            dashboard = json.loads(cast("str", content))
        except (TypeError, ValueError):
            continue
        if not isinstance(dashboard, dict) or not isinstance(dashboard.get("panels"), list):
            continue
        removed, uid = _process_dashboard(manifest, name, dashboard, found)
        removed_dashboard = removed_dashboard or removed
        if uid:
            dashboard_uids.add(uid)
    if dashboard_uids:
        metadata = _g(manifest.setdefault("metadata", {}))
        annotations = _g(metadata.get("annotations") or {})
        annotations["grafana_folder"] = GRAFANA_FOLDER
        metadata["annotations"] = annotations
    if removed_dashboard and not manifest.get("data") and not manifest.get("binaryData"):
        return (False, None)
    return (True, None)


def main() -> None:
    """Read ConfigMaps on stdin and rework the pinned Rancher dashboards."""
    manifests = list(yaml.safe_load_all(sys.stdin))
    found: set[str] = set()
    retained: list[object] = []
    for manifest in manifests:
        keep, _uid = _process_manifest(manifest, found)
        if not keep:
            continue
        retained.append(manifest)
    if found != RANCHER_DASHBOARD_UIDS:
        raise RuntimeError(
            "The pinned chart is missing Rancher dashboards: "
            + ", ".join(sorted(RANCHER_DASHBOARD_UIDS - found))
        )
    yaml.safe_dump_all(retained, sys.stdout, sort_keys=False)


if __name__ == "__main__":
    main()
