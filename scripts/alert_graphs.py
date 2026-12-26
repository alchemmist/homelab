#!/usr/bin/env python3
"""Generate Git-owned alert graph dashboards and annotation-only Helm overrides.

Reads rendered owning charts, never live alert data. Conditions/labels/routing are
not changed. Requires Helm and PyYAML, like the repository's chart contract tests.
"""

import argparse
import hashlib
import json
import re
import subprocess
import textwrap
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import cast, override

import yaml

ROOT = Path(__file__).resolve().parents[1]
OWNERS = [
    "prometheus",
    "alertmanager",
    "prometheus-operator",
    "node-exporter",
    "kube-state-metrics",
    "monitoring-k3s",
    "thanos",
    "loki",
    "lms",
]


def _quote_scan(expr: str) -> Iterator[tuple[int, str]]:
    """Yield (index, char) pairs, skipping characters inside string literals."""
    quote, escaped = None, False
    for i, char in enumerate(expr):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in ('"', "'", "`"):
            quote = char
        else:
            yield i, char


def _root_close(expr: str) -> int | None:
    """Return the index closing a leading top-level parenthesis, if balanced."""
    depth, close = 0, None
    for i, char in _quote_scan(expr):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                close = i
                break
    return close


def unparen(expr: str) -> str:
    """Strip redundant outer parentheses that wrap the whole expression."""
    expr = expr.strip()
    while expr.startswith("(") and expr.endswith(")"):
        if _root_close(expr) != len(expr) - 1:
            break
        expr = expr[1:-1].strip()
    return expr


def _top_level(expr: str) -> Iterator[int]:
    """Yield indices of characters outside brackets and string literals."""
    depth = 0
    for i, char in _quote_scan(expr):
        if char in "({[":
            depth += 1
        elif char in ")}]":
            depth -= 1
        elif depth == 0:
            yield i


def diagnostic(expr: str) -> tuple[str, float | None, str]:
    """Remove only a root numeric comparison; never rewrite inner PromQL logic."""
    expr = unparen(expr)
    for i in _top_level(expr):
        if expr[i] in "<>!=":
            match = re.fullmatch(
                r"(?:==|!=|>=|<=|>|<)\s*(?:bool\s+)?(-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)",
                expr[i:].strip(),
            )
            if match:
                return (
                    expr[:i].strip(),
                    float(match[1]),
                    "Root threshold removed; the panel shows the measured operand.",
                )
    return (
        expr,
        None,
        "Exact rule expression; gaps mean no matching evaluation "
        "or missing telemetry, not proof of health.",
    )


def operands(expr: str) -> list[tuple[str, float | None, str]]:
    """Expose logical/comparison inputs without mutating the actual alert rule.

    For complex vector comparisons the exact expression is kept rather than
    guessing which modifier belongs to which operand.
    """
    expr = unparen(expr)
    for i in _top_level(expr):
        match = re.match(r"\s+(?:and|or|unless)\s+", expr[i:])
        if match:
            right = expr[i + match.end() :].strip()
            right = re.sub(r"^(?:on|ignoring)\s*\([^)]*\)\s*", "", right)
            return operands(expr[:i]) + operands(right)
    value, threshold, reason = diagnostic(expr)
    if threshold is not None:
        return [(value, threshold, reason)]
    return [(value, None, reason)]


def render_owner(owner: str) -> list[dict[str, object]]:
    """Render the owning chart and keep only its PrometheusRule documents."""
    app = cast(
        "dict[str, object]",
        yaml.safe_load((ROOT / "deploy/argocd/apps" / f"{owner}.yaml").read_text()),
    )
    spec = cast("dict[str, object]", app["spec"])
    source = cast("dict[str, object] | None", spec.get("source"))
    if source is None:
        sources = cast("list[dict[str, object]]", spec["sources"])
        source = next(s for s in sources if str(s.get("path", "")).startswith("charts/"))
    helm = cast("dict[str, object]", source.get("helm", {}))
    chart = ROOT / cast("str", source["path"])
    args = [
        "helm",
        "template",
        str(helm.get("releaseName", owner)),
        str(chart),
        "--namespace",
        str(cast("dict[str, object]", spec["destination"])["namespace"]),
    ]
    for filename in cast("list[str]", helm.get("valueFiles", [])):
        if filename == "alert-graphs.values.yaml":
            continue
        args += ["-f", str(chart / filename)]
    return [
        doc
        for doc in yaml.safe_load_all(subprocess.check_output(args, cwd=ROOT, text=True))
        if isinstance(doc, dict) and doc.get("kind") == "PrometheusRule"
    ]


def _rule_entries(
    resource: dict[str, object], owner: str, resource_name: str
) -> list[dict[str, object]]:
    """Flatten a rendered PrometheusRule into one entry per alert rule."""
    entries: list[dict[str, object]] = []
    for group in cast(
        "list[dict[str, object]]", cast("dict[str, object]", resource["spec"])["groups"]
    ):
        entries.extend(
            {
                "owner": owner,
                "resource": resource_name,
                "group": group["name"],
                "rule": rule,
            }
            for rule in cast("list[dict[str, object]]", group["rules"])
            if "alert" in rule
        )
    return entries


def _grafana_entry(path: Path, rule: dict[str, object]) -> dict[str, object]:
    """Build an inventory entry for one Grafana-managed alert rule."""
    queries = [
        str(cast("dict[str, object]", q["model"])["expr"])
        for q in cast("list[dict[str, object]]", rule["data"])
        if isinstance(q.get("model"), dict) and cast("dict[str, object]", q["model"]).get("expr")
    ]
    if not queries:
        raise ValueError("Grafana rule missing real metric query: " + str(rule["uid"]))
    return {
        "owner": "grafana-managed",
        "resource": str(path.relative_to(ROOT)),
        "group": rule["ruleGroup"],
        "uid": rule["uid"],
        "rule": {"alert": rule["title"], "expr": queries[0], "labels": rule["labels"]},
    }


def inventory() -> list[dict[str, object]]:
    """Collect flattened alert-rule entries from every owning chart and registry."""
    rules: list[dict[str, object]] = []
    for owner in OWNERS:
        for resource in render_owner(owner):
            rules.extend(
                _rule_entries(
                    resource, owner, str(cast("dict[str, object]", resource["metadata"])["name"])
                )
            )
    observer = ROOT / "deploy/platform/rancher/public-entry"
    rendered = subprocess.check_output(
        [
            "helm",
            "template",
            "rancher-public-entry",
            str(observer),
            "--namespace",
            "cattle-system",
        ],
        text=True,
    )
    for resource in yaml.safe_load_all(rendered):
        if isinstance(resource, dict) and resource.get("kind") == "PrometheusRule":
            rules.extend(
                _rule_entries(
                    resource,
                    "rancher",
                    str(cast("dict[str, object]", resource["metadata"])["name"]),
                )
            )
    for path in [
        ROOT / "docs/n8n/spi/alerts.json",
        ROOT / "docs/n8n/yandex-session-alerts.json",
    ]:
        rules.extend(
            _grafana_entry(path, rule)
            for rule in cast("list[dict[str, object]]", json.loads(path.read_text())["rules"])
        )
    return rules


def _validate_panel_ids(panel_ids: dict[str, dict[str, int]]) -> None:
    """Fail loudly on invalid or duplicate persistent panel IDs."""
    for uid, names in panel_ids.items():
        values = list(names.values())
        duplicated = len(set(values)) != len(values)
        malformed = any(type(v) is not int or v < 1 or v % 2 != 1 for v in values)
        if duplicated or malformed:
            raise ValueError("Invalid or duplicate persistent panel IDs: " + uid)


def _variant_targets(
    variants: "list[dict[str, object]]",
) -> "tuple[list[dict[str, object]], list[str], list[float]]":
    """Collect condition-input targets, reasons, and thresholds for alert variants."""
    targets: list[dict[str, object]] = []
    reasons: list[str] = []
    thresholds: list[float] = []
    for item in variants:
        for expr, threshold, reason in operands(
            str(cast("dict[str, object]", item["rule"])["expr"])
        ):
            if expr in ("vector(0)", "vector(1)") and len(variants) > 1:
                continue
            if expr not in {t["expr"] for t in targets}:
                targets.append(
                    {
                        "refId": str(len(targets) + 1),
                        "expr": expr,
                        "datasource": {"type": "prometheus", "uid": "prometheus"},
                    }
                )
            reasons.append(reason)
            if threshold is not None:
                thresholds.append(threshold)
    return targets, reasons, thresholds


def _apply_update_override(panel: "dict[str, object]") -> None:
    """Replace the update-available panel with one line per application identity.

    The alert has a single cluster identity; the diagnostic keeps stable app identities.
    """
    panel["targets"] = [
        {
            "refId": "1",
            "datasource": panel["datasource"],
            "legendFormat": "{{app}}",
            "expr": "max by (app) (socrat_software_update_available"
            '{job="monitoring-update-watch",latest!=""})',
        }
    ]
    panel["description"] = (
        "One line per application: 0 = up to date, 1 = newer stable release. "
        "Failed checks leave gaps."
    )
    panel["fieldConfig"] = {
        "defaults": {
            "min": 0,
            "max": 1,
            "decimals": 0,
            "custom": {"lineInterpolation": "stepAfter", "spanNulls": False},
        },
        "overrides": [],
    }


def build(
    rules: "list[dict[str, object]]", panel_ids: "dict[str, dict[str, int]] | None" = None
) -> "tuple[dict[str, dict[str, object]], dict[str, dict[str, object]], list[dict[str, object]]]":
    """Group rules into dashboards, panel ID mappings, and inventory rows.

    Append-only IDs preserve historical graph URLs when sorted rule names grow.

    The WireGuard mesh probes panel drops its horizontal thresholds: directions
    and fresh sources are distinct counts with different limits, so a shared
    threshold would misrepresent both series.

    The Authentik redundancy panel reads promotion state through equality
    comparisons without bool: matching replica counts, including zero,
    are preserved.
    """
    if panel_ids is None:
        panel_ids = {}
    _validate_panel_ids(panel_ids)
    grouped: defaultdict[tuple[str, str], list[dict[str, object]]] = defaultdict(list)
    for item in rules:
        grouped[(str(item["owner"]), str(cast("dict[str, object]", item["rule"])["alert"]))].append(
            item
        )
    dashboards: dict[str, dict[str, object]] = {}
    mappings: defaultdict[str, dict[str, object]] = defaultdict(dict)
    rows: list[dict[str, object]] = []
    for (owner, name), variants in sorted(grouped.items()):
        group = str(variants[0]["group"])
        uid = "alerts-" + hashlib.sha256((owner + "/" + group).encode()).hexdigest()[:16]
        dashboard = dashboards.setdefault(
            uid,
            {
                "uid": uid,
                "title": "Alerts / " + owner + " / " + group,
                "schemaVersion": 39,
                "version": 1,
                "editable": False,
                "timezone": "utc",
                "tags": ["socrat", "alert-diagnostics"],
                "refresh": "1m",
                "time": {"from": "now-1h", "to": "now"},
                "templating": {"list": []},
                "panels": [],
            },
        )
        targets, reasons, thresholds = _variant_targets(variants)
        known = panel_ids.setdefault(uid, {})
        if name not in known:
            known[name] = max(known.values(), default=-1) + 2
        base = known[name]
        panel: dict[str, object] = {
            "id": base,
            "type": "timeseries",
            "title": name,
            "description": "Condition inputs for "
            + name
            + ". "
            + " ".join(sorted(set(reasons)))
            + " This rule-scoped panel may show multiple affected series; "
            "identify the alert target by its legend labels.",
            "datasource": {"type": "prometheus", "uid": "prometheus"},
            "targets": targets,
            "gridPos": {"x": 0, "y": (base - 1) * 8, "w": 24, "h": 8},
            "fieldConfig": {
                "defaults": {
                    "custom": {
                        "drawStyle": "line",
                        "showPoints": "never",
                        "spanNulls": False,
                    },
                    "thresholds": {
                        "mode": "absolute",
                        "steps": [{"color": "green", "value": None}]
                        + [{"color": "gray", "value": t} for t in sorted(set(thresholds))],
                    },
                },
                "overrides": [],
            },
            "options": {
                "tooltip": {"mode": "multi"},
                "legend": {"displayMode": "table", "placement": "bottom"},
            },
        }
        if (owner, name) == ("monitoring-k3s", "SocratAuthentikRedundancyLost"):
            defaults = cast(
                "dict[str, object]", cast("dict[str, object]", panel["fieldConfig"])["defaults"]
            )
            defaults["color"] = {"mode": "thresholds"}
            defaults["thresholds"] = {
                "mode": "absolute",
                "steps": [
                    {"color": "red", "value": None},
                    {"color": "green", "value": 2},
                ],
            }
        if (owner, name) == ("monitoring-k3s", "SocratWireGuardMeshProbesIncomplete"):
            field_config = cast("dict[str, object]", panel["fieldConfig"])
            cast("dict[str, object]", field_config["defaults"]).pop("thresholds")
            panel["description"] = str(panel["description"]) + (
                " Expected: 30 directed paths and six fresh sources."
            )
        cast("list[dict[str, object]]", dashboard["panels"]).append(panel)
        state: dict[str, object] = {
            **panel,
            "id": base + 1,
            "title": name + " / matching rule evaluations",
            "description": "Exact firing-condition query. Empty is not zero: "
            "it may mean false condition or missing telemetry.",
            "gridPos": {"x": 0, "y": (base - 1) * 8 + 8, "w": 24, "h": 8},
            "targets": [
                {
                    "refId": str(i + 1),
                    "expr": str(cast("dict[str, object]", item["rule"])["expr"]),
                    "datasource": {"type": "prometheus", "uid": "prometheus"},
                }
                for i, item in enumerate(variants)
            ],
        }
        if (owner, name) == ("monitoring-k3s", "SocratSoftwareUpdateAvailable"):
            _apply_update_override(panel)
        cast("list[dict[str, object]]", dashboard["panels"]).append(state)
        spec: dict[str, object] = {
            "version": 1,
            "graphs": [
                {
                    "id": "primary",
                    "title": name,
                    "dashboard_uid": uid,
                    "panel_id": base,
                    "variables": {},
                    "before_seconds": 1800,
                    "after_seconds": 300,
                },
                {
                    "id": "condition",
                    "title": name + " / rule evaluations",
                    "dashboard_uid": uid,
                    "panel_id": base + 1,
                    "variables": {},
                    "before_seconds": 7200,
                    "after_seconds": 300,
                },
            ],
        }
        mappings[owner][name] = spec
        rows.extend(
            {
                "owner": owner,
                "resource": item["resource"],
                "group": item["group"],
                "alert": name,
                "expr": str(cast("dict[str, object]", item["rule"])["expr"]),
                "uid": item.get("uid"),
                "graphs": spec,
            }
            for item in variants
        )
    return dashboards, dict(mappings), rows


KUBE_PROMETHEUS_OWNERS = (
    "prometheus",
    "alertmanager",
    "prometheus-operator",
    "node-exporter",
    "kube-state-metrics",
)


def _kube_prometheus_value(owner: str, mapping: "dict[str, object]") -> "dict[str, object]":
    """Render annotation overrides layered on kube-prometheus-stack defaults.

    Helm replaces lists, so every original field/group/recording rule is
    retained with annotations changed only; exact rendered rules are re-verified.
    """
    value: dict[str, object] = {
        "kube-prometheus-stack": {
            "defaultRules": {
                "additionalRuleAnnotations": {
                    name: {"spi_graphs": json.dumps(spec, separators=(",", ":"))}
                    for name, spec in mapping.items()
                }
            }
        }
    }
    defaults = cast(
        "dict[str, object]",
        yaml.safe_load((ROOT / "charts" / owner / "values.yaml").read_text())[
            "kube-prometheus-stack"
        ],
    )
    extra = defaults.get("additionalPrometheusRulesMap")
    if extra:
        for resource in cast("dict[str, dict[str, object]]", extra).values():
            for group in cast("list[dict[str, object]]", resource.get("groups", [])):
                for rule in cast("list[dict[str, object]]", group.get("rules", [])):
                    if rule.get("alert") in mapping:
                        annotations = cast("dict[str, object]", rule.setdefault("annotations", {}))
                        annotations["spi_graphs"] = json.dumps(
                            mapping[str(rule["alert"])], separators=(",", ":")
                        )
        cast("dict[str, object]", value["kube-prometheus-stack"])[
            "additionalPrometheusRulesMap"
        ] = extra
    return value


_LONG_SCALAR_LENGTH = 72
_YAML_LINE_WIDTH = 100


class _GraphValuesDumper(yaml.SafeDumper):
    """Emit annotation-only Helm values in the repository's canonical style."""

    @override
    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        """Indent sequences under their mapping key, like the owning values files."""
        super().increase_indent(flow, indentless=False)

    @override
    def write_folded(self, text: str) -> None:
        """Keep indivisible compact JSON words alone on otherwise overlong lines.

        PyYAML wraps *after* an overlong word; fold before it instead, but only
        when YAML's single spaces will reconstruct the exact string.
        """
        if text.startswith('{"version":'):
            lines = textwrap.wrap(
                text,
                width=_YAML_LINE_WIDTH - (self.indent or 0),
                break_on_hyphens=False,
                break_long_words=False,
            )
            if " ".join(lines) == text:
                self.write_indicator(">-", need_whitespace=True)
                for line in lines:
                    self.write_indent()
                    self.write_indicator(line, need_whitespace=False)
                self.write_line_break()
                return
        super().write_folded(text)


def _graph_scalar(dumper: _GraphValuesDumper, value: str) -> yaml.ScalarNode:
    """Keep multiline PromQL literal and long single-line annotations folded."""
    style = None
    if "\n" in value:
        style = "|"
    elif len(value) > _LONG_SCALAR_LENGTH:
        style = ">"
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_GraphValuesDumper.add_representer(str, _graph_scalar)


def _dump_graph_values(value: dict[str, object]) -> str:
    """Serialize generated values deterministically without changing scalar content."""
    return yaml.dump(
        value,
        Dumper=_GraphValuesDumper,
        sort_keys=True,
        explicit_start=True,
        explicit_end=True,
    )


def outputs(
    rules: "list[dict[str, object]]",
) -> "tuple[dict[Path, str], dict[str, dict[str, object]]]":
    """Assemble every generated alert-graph artifact keyed by output path."""
    registry_path = ROOT / "deploy/monitoring/alert-graph-panel-ids.json"
    registry = cast("dict[str, object]", json.loads(registry_path.read_text()))
    if registry["schemaVersion"] != 1:
        msg = "Unsupported panel ID registry schema"
        raise ValueError(msg)
    dashboards, mappings, rows = build(
        rules, cast("dict[str, dict[str, int]]", registry["dashboards"])
    )
    result: dict[Path, str] = {registry_path: json.dumps(registry, indent=2, sort_keys=True) + "\n"}
    for uid, dashboard in dashboards.items():
        result[ROOT / "charts/monitoring-k3s/alert-dashboards" / f"{uid}.json"] = (
            json.dumps(dashboard, indent=2) + "\n"
        )
    result[ROOT / "docs/observability/monitoring/alert-graphs.inventory.json"] = (
        json.dumps(rows, indent=2) + "\n"
    )
    policy: dict[str, list[str]] = {
        uid + ":" + str(panel["id"]): []
        for uid, dashboard in dashboards.items()
        for panel in cast("list[dict[str, object]]", dashboard["panels"])
    }
    result[ROOT / "charts/grafana/alert-graphs.policy.values.yaml"] = yaml.safe_dump(
        {"alertGraphs": {"panels": policy}},
        sort_keys=True,
        explicit_start=True,
        explicit_end=True,
    )
    for owner, mapping in mappings.items():
        if owner == "grafana-managed":
            continue
        if owner in KUBE_PROMETHEUS_OWNERS:
            value = _kube_prometheus_value(owner, mapping)
        else:
            value = {
                "alertGraphAnnotations": {
                    name: json.dumps(spec, separators=(",", ":")) for name, spec in mapping.items()
                }
            }
        if owner == "lms":
            value = {**value, "lms-database-ha": value}
        directory = ROOT / (
            "deploy/platform/rancher/public-entry" if owner == "rancher" else "charts/" + owner
        )
        result[directory / "alert-graphs.values.yaml"] = (
            "# Generated by scripts/alert_graphs.py; conditions and routing unchanged.\n"
            + _dump_graph_values(value)
        )
    return result, mappings


def sync_rancher_stack(mappings: dict[str, dict[str, object]]) -> None:
    """Update Rancher's deployment annotations alongside the generated YAML."""
    stack = ROOT / "kosm.toml"
    header = "[rancher.public_entry.alertGraphAnnotations]"
    values = mappings["rancher"]
    lines = [
        f"{json.dumps(name)} = {json.dumps(json.dumps(spec, separators=(',', ':')))}"
        for name, spec in sorted(values.items())
    ]
    text = stack.read_text()
    start = text.index(header)
    end = text.index("\n[", start + len(header))
    stack.write_text(text[:start] + header + "\n" + "\n".join(lines) + "\n" + text[end:])


def main() -> None:
    """Regenerate every alert-graph artifact from the rendered owning charts."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    rules = inventory()
    generated, mappings = outputs(rules)
    for path, content in generated.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    sync_rancher_stack(mappings)
    for relative in ("docs/n8n/spi/alerts.json", "docs/n8n/yandex-session-alerts.json"):
        path = ROOT / relative
        obj = cast("dict[str, object]", json.loads(path.read_text()))
        for rule in cast("list[dict[str, object]]", obj["rules"]):
            spec = cast("dict[str, object]", mappings["grafana-managed"][str(rule["title"])])
            annotations = cast("dict[str, object]", rule.setdefault("annotations", {}))
            annotations["spi_graphs"] = json.dumps(spec, separators=(",", ":"))
            graphs = cast("list[dict[str, object]]", spec["graphs"])
            annotations["__dashboardUid__"] = graphs[0]["dashboard_uid"]
            annotations["__panelId__"] = str(graphs[0]["panel_id"])
        path.write_text(json.dumps(obj, indent=2) + "\n")
    print(
        "Rules:",
        len(rules),
        "unique mappings:",
        sum(map(len, mappings.values())),
        "dashboards:",
        sum("alert-dashboards" in str(p) for p in generated),
    )


if __name__ == "__main__":
    main()
