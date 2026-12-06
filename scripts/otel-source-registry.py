"""Verify the telemetry source registry against live cluster scrape sources."""

import argparse
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import urllib.parse
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

type _JSON = dict[str, object]
type _LIKE = dict[str, str]
type _Query = tuple[int, str, str]

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "otel_preflight", ROOT / "scripts/otel-migration-preflight.py"
)
if _SPEC is None or _SPEC.loader is None:
    msg = "Unable to load the migration preflight helper"
    raise RuntimeError(msg)
PREFLIGHT = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(PREFLIGHT)
NAMESPACE = "cattle-monitoring-system"
CLUSTER_JOBS = {
    "cattle-monitoring-system/thanos",
    "litellm",
    "vllm",
    "kube-prometheus-stack-alertmanager",
    "apiserver",
    "coredns",
    "kube-prometheus-stack-grafana",
    "kube-state-metrics",
    "kubelet",
    "kube-prometheus-stack-operator",
    "kube-prometheus-stack-prometheus",
    "kube-prometheus-stack-thanos-discovery",
    "kube-etcd",
    "service-probes-exporter",
    "service-probes",
    "traefik",
}
LOCAL_JOBS = {"node-exporter"}
PUBLIC_METRICS_PATHS = frozenset({"/metrics", "/metrics/cadvisor", "/metrics/probes", "/probe"})
SENSITIVE = re.compile(
    r"token|secret|password|cookie|credential|authorization|bearer|api[_-]?key|^key$|username",
    re.IGNORECASE,
)


def digest(value: object) -> str:
    """Return the stable canonical digest of one registry value."""
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _scrub_text(value: str, key: str) -> object:
    """Redact one string by key name or url shape."""
    if key in {"path", "metricsPath"} and value not in PUBLIC_METRICS_PATHS:
        return "<redacted-path>"
    if "://" in value:
        try:
            return identity(value)
        except ValueError:
            return "<redacted-url>"
    return value


def scrub(value: object, key: str = "") -> object:
    """Remove sensitive values from one registry value and its children."""
    if SENSITIVE.search(key):
        return "<redacted>"
    if isinstance(value, dict):
        return {name: scrub(item, name) for name, item in value.items()}
    if isinstance(value, list):
        return [scrub(item, key) for item in value]
    if isinstance(value, str):
        return _scrub_text(value, key)
    return value


def monitor_key(kind: str, namespace: str, name: str) -> str:
    """Return the canonical catalog key of one monitor object."""
    kinds = {
        "ServiceMonitor": "serviceMonitor",
        "PodMonitor": "podMonitor",
        "Probe": "probe",
        "ScrapeConfig": "scrapeConfig",
    }
    return f"{kinds[kind]}/{namespace}/{name}"


def selected(selector: _JSON, attributes: _LIKE) -> bool:
    """Return whether one selector matches the given attributes."""
    labels = cast("_JSON", selector.get("matchLabels", {}))
    if any(attributes.get(key) != value for key, value in labels.items()):
        return False
    for expression in cast("list[_JSON]", selector.get("matchExpressions", [])):
        key, operation = cast("str", expression["key"]), expression["operator"]
        values = cast("list[object]", expression.get("values", []))
        if operation == "In" and attributes.get(key) not in values:
            return False
        if operation == "NotIn" and key in attributes and attributes[key] in values:
            return False
        if operation == "Exists" and key not in attributes:
            return False
        if operation == "DoesNotExist" and key in attributes:
            return False
        if not isinstance(operation, str) or operation not in {
            "In",
            "NotIn",
            "Exists",
            "DoesNotExist",
        }:
            msg = "Unsupported label selector operator"
            raise ValueError(msg)
    return True


def monitor_selected(item: _JSON, prometheus: _JSON, namespaces: dict[str, _LIKE]) -> bool:
    """Return whether the prometheus selector selects one monitor."""
    prefix = {
        "ServiceMonitor": "serviceMonitor",
        "PodMonitor": "podMonitor",
        "Probe": "probe",
        "ScrapeConfig": "scrapeConfig",
    }[cast("str", item["kind"])]
    spec = cast("_JSON", prometheus["spec"])
    selector = spec.get(prefix + "Selector")
    if selector is None:
        return False
    metadata = cast("_JSON", item["metadata"])
    if not selected(cast("_JSON", selector), cast("_LIKE", metadata.get("labels", {}))):
        return False
    namespace_selector = spec.get(prefix + "NamespaceSelector")
    if namespace_selector is None:
        prom_metadata = cast("_JSON", prometheus["metadata"])
        return cast("str", metadata["namespace"]) == cast("str", prom_metadata["namespace"])
    return selected(
        cast("_JSON", namespace_selector),
        namespaces.get(cast("str", metadata["namespace"]), {}),
    )


def identity(value: str) -> str:
    """Redact one url to its scheme, host and a tagged path hash."""
    if "://" not in value:
        return value
    url = urllib.parse.urlsplit(value)
    host = url.hostname or "<unknown>"
    if url.port:
        host += ":" + str(url.port)
    return (
        url.scheme
        + "://"
        + host
        + "/<redacted-path>#"
        + hashlib.sha256(value.encode()).hexdigest()[:16]
    )


MIN_SCRAPE_POOL_PARTS = 4


def target_summary(target: _JSON) -> dict[str, object]:
    """Summarize one live scrape target without exposing its path."""
    labels = cast("_LIKE", target.get("labels", {}))
    url = urllib.parse.urlsplit(cast("str", target["scrapeUrl"]))
    path = url.path if url.path in PUBLIC_METRICS_PATHS else "<redacted-path>"
    pool = cast("str", target["scrapePool"])
    parts = pool.split("/")
    if len(parts) < MIN_SCRAPE_POOL_PARTS or not parts[-1].isdigit():
        msg = "Unsupported scrape-pool identity"
        raise ValueError(msg)
    job = labels.get("job", "")
    owner = (
        "node-systemd-agent"
        if job in LOCAL_JOBS
        else "cluster-collector@socrat-0"
        if job in CLUSTER_JOBS
        else None
    )
    return {
        "scrapePool": pool,
        "monitor": "/".join(parts[:-1]),
        "endpointIndex": int(parts[-1]),
        "job": job,
        "identity": identity(labels.get("instance", "")),
        "labelNames": sorted(labels),
        "scheme": url.scheme,
        "metricsPath": path,
        "health": target.get("health"),
        "scrapeInterval": target.get("scrapeInterval"),
        "scrapeTimeout": target.get("scrapeTimeout"),
        "futureOwner": owner,
    }


def expressions(document: _JSON) -> Iterator[_Query]:
    """Yield the promql query of each panel target in one dashboard."""
    for panel in cast("list[_JSON]", document.get("panels", [])):
        for index, target in enumerate(cast("list[_JSON]", panel.get("targets", []))):
            expression = target.get("expr")
            if isinstance(expression, str) and expression:
                ref = cast("str", target.get("refId", str(index)))
                yield cast("int", panel["id"]), ref, expression
        nested = panel.get("panels")
        if nested:
            yield from expressions({"panels": nested})


def consumers(rule_document: _JSON, configmaps: _JSON) -> dict[str, object]:
    """Collect the promql consumers of the registry's exported rules."""
    rules: list[dict[str, object]] = []
    for group in cast("list[_JSON]", rule_document.get("groups", [])):
        for rule in cast("list[_JSON]", group["rules"]):
            expression = rule.get("query")
            if not isinstance(expression, str) or not expression:
                msg = "Rule without a PromQL expression"
                raise ValueError(msg)
            rules.append(
                {
                    "group": group["name"],
                    "name": rule["name"],
                    "type": rule["type"],
                    "expressionSHA256": digest(expression),
                    "health": rule.get("health"),
                }
            )
    dashboards: list[dict[str, object]] = []
    uids: set[object] = set()
    for item in cast("list[_JSON]", configmaps.get("items", [])):
        metadata = cast("_JSON", item["metadata"])
        for filename, content in cast("dict[str, str]", item.get("data", {})).items():
            if not filename.endswith(".json"):
                continue
            document = cast("_JSON", json.loads(content))
            uid = document.get("uid")
            if not uid:
                msg = "Dashboard has no stable UID"
                raise ValueError(msg)
            if uid in uids:
                msg = "Dashboard UID is provisioned more than once"
                raise ValueError(msg)
            uids.add(uid)
            queries = [
                {
                    "panel": panel,
                    "refId": ref,
                    "expressionSHA256": digest(expression),
                }
                for panel, ref, expression in expressions(document)
            ]
            dashboards.append(
                {
                    "uid": uid,
                    "queryCount": len(queries),
                    "queries": queries,
                    "refresh": document.get("refresh"),
                    "sourceConfigMap": cast("str", metadata["namespace"])
                    + "/"
                    + cast("str", metadata["name"]),
                }
            )
    return {
        "rules": rules,
        "dashboards": sorted(dashboards, key=lambda item: cast("str", item["uid"])),
    }


def build(
    monitors: _JSON,
    targets: _JSON,
    prometheus: _JSON,
    namespaces: _JSON,
    rules: _JSON,
    configmaps: _JSON,
) -> dict[str, object]:
    """Build the full source registry report from the observed cluster inputs."""
    namespace_labels: dict[str, _LIKE] = {
        cast("str", cast("_JSON", item["metadata"])["name"]): cast(
            "_LIKE", cast("_JSON", item["metadata"]).get("labels", {})
        )
        for item in cast("list[_JSON]", namespaces["items"])
    }
    catalog: dict[str, dict[str, object]] = {}
    for item in cast("list[_JSON]", monitors["items"]):
        metadata = cast("_JSON", item["metadata"])
        key = monitor_key(
            cast("str", item["kind"]),
            cast("str", metadata["namespace"]),
            cast("str", metadata["name"]),
        )
        spec = cast("_JSON", item["spec"])
        endpoints = cast("list[object]", spec.get("endpoints", spec.get("podMetricsEndpoints", [])))
        catalog[key] = {
            "kind": item["kind"],
            "namespace": metadata["namespace"],
            "name": metadata["name"],
            "resourceVersion": metadata["resourceVersion"],
            "selectedByPrometheus": monitor_selected(item, prometheus, namespace_labels),
            "specSHA256": digest(item["spec"]),
            "spec": scrub(item["spec"]),
            "endpointCount": len(endpoints),
            "activeTargetCount": 0,
        }
    active = [target_summary(target) for target in cast("list[_JSON]", targets["activeTargets"])]
    errors: list[str] = []
    intervals: Counter[str] = Counter()
    for target in active:
        key = cast("str", target["monitor"])
        pool = cast("str", target["scrapePool"])
        if key not in catalog:
            errors.append("Active target has no monitor: " + pool)
            continue
        entry = catalog[key]
        entry["activeTargetCount"] = cast("int", entry["activeTargetCount"]) + 1
        if not entry["selectedByPrometheus"]:
            errors.append("Active target monitor is outside the inventoried selectors: " + key)
        if cast("int", target["endpointIndex"]) >= cast("int", entry["endpointCount"]):
            errors.append("Active target endpoint is absent: " + pool)
        if target["futureOwner"] is None:
            errors.append("Unknown scrape owner for job: " + cast("str", target["job"]))
        if target["health"] != "up":
            errors.append("Unhealthy target: " + pool)
        intervals[cast("str", target["scrapeInterval"])] += 1
    if not active:
        errors.append("No active targets")
    consumption = consumers(rules, configmaps)
    if not consumption["rules"] or not consumption["dashboards"]:
        errors.append("Missing rule or dashboard consumers")
    return {
        "schemaVersion": 1,
        "collectedAt": datetime.now(UTC).isoformat(),
        "liveInventoryVerified": not errors,
        "readyForCutover": False,
        "errors": errors,
        "activeTargetCount": len(active),
        "activeIntervals": dict(intervals),
        "jobTargetCounts": dict(sorted(Counter(target["job"] for target in active).items())),
        "droppedTargetCount": len(cast("list[object]", targets.get("droppedTargets", []))),
        "sources": catalog,
        "targets": active,
        "consumers": consumption,
        "sourceCapabilitiesVerified": False,
        "findings": [
            {
                "kind": "scrape-frequency",
                "targets": sum(count for interval, count in intervals.items() if interval != "5s"),
                "description": (
                    "Non-5s live scrape intervals must be translated and load-tested; "
                    "do not infer frequency from global defaults."
                ),
            },
            {
                "kind": "discovery",
                "description": (
                    "Unselected or empty monitors remain inventoried but are not "
                    "automatically activated by migration."
                ),
            },
            {
                "kind": "source-refresh",
                "description": (
                    "GPU and metrics-disk source refresh still requires live timer/collector "
                    "verification independently of scrape frequency."
                ),
            },
            {
                "kind": "fallback",
                "description": (
                    "Current node-exporter is a Kubernetes DaemonSet; native fallback "
                    "collection needs an independent host source, not just a systemd OTel agent."
                ),
            },
        ],
    }


HOST_PRODUCER_PROBE = """import json, re, subprocess
from pathlib import Path
files=[]
for path in sorted(Path('/var/lib/node_exporter/textfile_collector').glob('*.prom')):
    families={}
    for line in path.read_text().splitlines():
        if line.startswith('# TYPE '):
            fields=line.split()
            families[fields[2]]=fields[3]
        elif line and not line.startswith('#'):
            match=re.match(r'([a-zA-Z_:][a-zA-Z0-9_:]*)',line)
            if match:
                families.setdefault(match.group(1),'untyped')
    files.append({'file':path.name,'families':families})
result=subprocess.run(['systemctl','show','monitoring-gpu.timer','monitoring-vpn.timer',
    '--no-pager','--property=Id,LoadState,ActiveState,TimersMonotonic'],capture_output=True,text=True)
if result.returncode:
    raise RuntimeError('timer inspection failed')
print(json.dumps({'files':files,'timers':result.stdout}))
"""


def host_producers(hosts: list[str]) -> dict[str, dict[str, object]]:
    """Probe each host for its timer and file metric producers."""
    result: dict[str, dict[str, object]] = {}
    for node in hosts:
        observed = dict(PREFLIGHT.remote(node, ["python3", "-c", HOST_PRODUCER_PROBE]))
        timers: dict[str, dict[str, object]] = {}
        payload = observed.pop("timers")
        for block in payload.strip().split("\n\n"):
            fields = [line.split("=", 1) for line in block.splitlines() if "=" in line]
            properties = dict(fields)
            if properties.get("LoadState") != "loaded":
                continue
            intervals = [value for name, value in fields if name == "TimersMonotonic"]
            matches = [
                re.search(r"OnUnitActiveUSec=([^ ;}]+)", value)
                for value in intervals
                if "OnUnitActiveUSec=" in value
            ]
            found = next((match for match in matches if match is not None), None)
            active_interval = found.group(1) if found else None
            timers[properties["Id"]] = {
                "active": properties.get("ActiveState") == "active",
                "refreshInterval": active_interval,
            }
        observed["timers"] = timers
        for item in cast("list[dict[str, object]]", observed["files"]):
            item["producer"] = {
                "nvidia.prom": "monitoring_gpu",
                "vpn.prom": "monitoring_vpn",
                "socrat-metrics-disk.prom": "thanos-disk-daemonset",
            }.get(cast("str", item["file"]))
        result[node] = observed
    return result


def attach_producers(
    registry: dict[str, object],
    producers: dict[str, dict[str, object]],
    daemonsets: _JSON,
) -> dict[str, object]:
    """Attach producer ownership to the registry and record verification gaps."""
    errors = cast("list[str]", registry["errors"])
    for node, observed in producers.items():
        files = cast("list[dict[str, object]]", observed["files"])
        for item in files:
            if item["producer"] is None:
                errors.append(
                    "Unregistered textfile producer on " + node + ": " + cast("str", item["file"])
                )
    required = [
        ("socrat-0", "nvidia.prom", "monitoring-gpu.timer"),
        ("socrat-2", "vpn.prom", "monitoring-vpn.timer"),
    ]
    for node, filename, timer in required:
        observed = producers.get(node, {})
        files = cast("list[dict[str, object]]", observed.get("files", []))
        if not any(item["file"] == filename for item in files):
            errors.append("Required producer file is missing: " + node + "/" + filename)
        timers = cast("dict[str, dict[str, object]]", observed.get("timers", {}))
        if not timers.get(timer, {}).get("active"):
            errors.append("Required producer timer is not active: " + node + "/" + timer)
    disk = next(
        (
            item
            for item in cast("list[_JSON]", daemonsets["items"])
            if cast("_JSON", item["metadata"])["name"] == "thanos-disk"
        ),
        None,
    )
    if disk is None:
        errors.append("Thanos disk producer was not inventoried")
        disk_interval = None
    else:
        template = cast("_JSON", cast("_JSON", disk["spec"])["template"])
        pod = cast("_JSON", template["spec"])
        container = cast("list[_JSON]", pod["containers"])[0]
        env = cast("list[_JSON]", container.get("env", []))
        disk_interval = next(
            (item.get("value") for item in env if item["name"] == "INTERVAL_SECONDS"),
            None,
        )
    registry["hostProducers"] = producers
    registry["diskProducerRefreshSeconds"] = disk_interval
    registry["liveInventoryVerified"] = not errors
    registry["metricsSourceRegistryVerified"] = not errors and set(producers) == {
        "socrat-0",
        "socrat-1",
        "socrat-2",
        "socrat-3",
    }
    registry["sourceRegistryVerified"] = False
    registry["logTraceSourcesVerified"] = False
    return registry


def _single_prometheus(items: object) -> "dict[str, object]":
    """Return the one expected Prometheus resource or fail the preflight."""
    if not isinstance(items, list) or len(items) != 1:
        msg = "Expected exactly one Prometheus resource"
        raise ValueError(msg)
    return cast("dict[str, object]", items[0])


def main() -> int | None:
    """Collect the live cluster inputs and write the source registry report."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--ssh-host", default="socrat-0")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        host = args.ssh_host
        monitors = PREFLIGHT.kube(
            host,
            NAMESPACE,
            "get",
            "servicemonitors,podmonitors,probes,scrapeconfigs",
            "-A",
            "-o",
            "json",
        )
        targets = PREFLIGHT.prometheus(host, NAMESPACE, "targets")
        prom_result = PREFLIGHT.kube(host, NAMESPACE, "get", "prometheus", "-o", "json")["items"]
        prom = cast("list[object]", prom_result)
        namespaces = PREFLIGHT.kube(host, NAMESPACE, "get", "namespaces", "-o", "json")
        rules = PREFLIGHT.prometheus(host, NAMESPACE, "rules")
        configmaps = PREFLIGHT.kube(
            host,
            NAMESPACE,
            "get",
            "configmaps",
            "-A",
            "-l",
            "grafana_dashboard=1",
            "-o",
            "json",
        )
        result = build(monitors, targets, _single_prometheus(prom), namespaces, rules, configmaps)
        producers = host_producers(["socrat-0", "socrat-1", "socrat-2", "socrat-3"])
        daemonsets = PREFLIGHT.kube(host, NAMESPACE, "get", "daemonsets", "-o", "json")
        attach_producers(result, producers, daemonsets)
        PREFLIGHT.save(args.output, result)
        print(
            json.dumps(
                {
                    key: result[key]
                    for key in (
                        "liveInventoryVerified",
                        "activeTargetCount",
                        "activeIntervals",
                        "errors",
                    )
                },
                indent=2,
            )
        )
        return 0 if result["liveInventoryVerified"] else 1
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        subprocess.SubprocessError,
    ) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
