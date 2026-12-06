"""Collect and evaluate the OpenTelemetry migration inventory against a policy."""

import argparse
import json
import math
import os
import shlex
import subprocess
import sys
import time
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

type _JSON = dict[str, object]

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POLICY = ROOT / "deploy/monitoring/otel-migration-policy.json"
NATIVE_FRESH_TARGET_MIN = 78
MAX_CLOCK_SKEW_SECONDS = 60
MINIMUM_FREE_FRACTION = 0.2
OBSERVATION_AGE_LIMIT_SECONDS = 900
NODE_PROBE = """import json, os, socket, time
from pathlib import Path
filesystem = os.statvfs('/var/lib')
memory = dict(line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines())
print(json.dumps({'hostname': socket.gethostname(), 'observedAt': time.time(),
 'diskTotalBytes': filesystem.f_blocks * filesystem.f_frsize,
 'diskAvailableBytes': filesystem.f_bavail * filesystem.f_frsize,
 'memoryAvailableBytes': int(memory['MemAvailable'].split()[0]) * 1024}))
"""


def remote(host: str, arguments: list[str]) -> _JSON:
    """Run one read-only SSH probe on the host and parse its JSON output."""
    result = subprocess.run(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            host,
            shlex.join(arguments),
        ],
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    if result.returncode:
        message = f"{host}: read-only probe failed (exit {result.returncode})"
        raise RuntimeError(message)
    return cast("_JSON", json.loads(result.stdout))


def kube(host: str, namespace: str, *arguments: str) -> _JSON:
    """Run one read-only kubectl command in the namespace via the host."""
    return remote(host, ["kubectl", "-n", namespace, *arguments])


def prometheus(host: str, namespace: str, endpoint: str) -> object:
    """Read one Prometheus API endpoint through the in-cluster proxy."""
    path = (
        f"/api/v1/namespaces/{namespace}"
        "/services/http:kube-prometheus-stack-prometheus:9090"
        f"/proxy/api/v1/{endpoint}"
    )
    payload = kube(host, namespace, "get", "--raw", path)
    if payload.get("status") != "success":
        message = "Prometheus read-only API failed"
        raise RuntimeError(message)
    return payload["data"]


def monitor_summary(document: _JSON) -> list[dict[str, object]]:
    """Summarize inventory items with endpoint counts and authentication."""
    summaries: list[dict[str, object]] = []
    for item in cast("list[_JSON]", document.get("items", [])):
        spec = cast("_JSON", item.get("spec", {}))
        endpoints = cast("list[_JSON]", spec.get("endpoints", spec.get("podMetricsEndpoints", [])))
        metadata = cast("_JSON", item.get("metadata", {}))
        summaries.append(
            {
                "kind": cast("str", item["kind"]),
                "namespace": cast("str", metadata["namespace"]),
                "name": cast("str", metadata["name"]),
                "endpointCount": len(endpoints),
                "intervals": [endpoint.get("interval", "inherited") for endpoint in endpoints],
                "requiresAuthentication": any(
                    any(
                        key in endpoint
                        for key in (
                            "authorization",
                            "basicAuth",
                            "oauth2",
                            "bearerTokenSecret",
                            "bearerTokenFile",
                        )
                    )
                    for endpoint in endpoints
                ),
            }
        )
    return summaries


def native_query(host: str, namespace: str, expression: str) -> _JSON:
    """Run one promtool instant query inside the Prometheus pod."""
    return remote(
        host,
        [
            "kubectl",
            "-n",
            namespace,
            "exec",
            "prometheus-kube-prometheus-stack-prometheus-0",
            "-c",
            "prometheus",
            "--",
            "/bin/promtool",
            "query",
            "instant",
            "--format=json",
            "http://127.0.0.1:9090",
            expression,
        ],
    )


def collect(policy: _JSON, host: str) -> dict[str, object]:
    """Collect the read-only migration inventory from the cluster."""
    namespace = cast("str", policy["namespace"])
    nodes: dict[str, _JSON] = {}
    for node in cast("list[str]", policy["nodes"]):
        nodes[node] = remote(node, ["python3", "-c", NODE_PROBE])
    resources = cast(
        "list[_JSON]", kube(host, namespace, "get", "prometheus", "-o", "json")["items"]
    )
    native = any(
        cast("_JSON", item["spec"]).get("enableOTLPReceiver")
        and cast("_JSON", item["spec"]).get("listenLocal")
        for item in resources
    )
    if native:
        points = cast(
            "list[_JSON]",
            native_query(host, namespace, "up and (time()-timestamp(up)<20)"),
        )
        targets = [
            {
                "labels": point["metric"],
                "health": "up" if cast("list[object]", point["value"])[1] == "1" else "down",
                "scrapeInterval": "5s",
                "scrapeTimeout": "4s",
            }
            for point in points
        ]
        if len(targets) < NATIVE_FRESH_TARGET_MIN:
            message = "Native production has fewer than the contracted 78 fresh source targets"
            raise RuntimeError(message)
    else:
        targets_raw = prometheus(host, namespace, "targets")
        targets = cast("list[_JSON]", cast("_JSON", targets_raw)["activeTargets"])
    target_summaries = [
        {
            "job": cast("_JSON", target.get("labels", {})).get("job"),
            "instance": cast("_JSON", target.get("labels", {})).get("instance"),
            "health": target.get("health"),
            "scrapeInterval": target.get("scrapeInterval"),
            "scrapeTimeout": target.get("scrapeTimeout"),
        }
        for target in targets
    ]
    prometheus_summaries = [
        {
            "name": cast("str", cast("_JSON", item["metadata"])["name"]),
            "version": cast("_JSON", item["spec"]).get("version"),
            "scrapeInterval": cast("_JSON", item["spec"]).get("scrapeInterval"),
            "evaluationInterval": cast("_JSON", item["spec"]).get("evaluationInterval"),
            "retention": cast("_JSON", item["spec"]).get("retention"),
            "enableAdminAPI": cast("_JSON", item["spec"]).get("enableAdminAPI", False),
            "enableOTLPReceiver": cast("_JSON", item["spec"]).get("enableOTLPReceiver", False),
        }
        for item in resources
    ]
    monitors = kube(
        host,
        namespace,
        "get",
        "servicemonitors,podmonitors,probes,scrapeconfigs",
        "-A",
        "-o",
        "json",
    )
    disk_query = urllib.parse.urlencode({"query": "socrat_metrics_directory_bytes"})
    disk_result = (
        cast("list[_JSON]", native_query(host, namespace, "socrat_metrics_directory_bytes"))
        if native
        else cast(
            "list[_JSON]",
            cast("_JSON", prometheus(host, namespace, "query?" + disk_query))["result"],
        )
    )
    directories = [
        {
            "node": cast("_JSON", item["metric"]).get("node"),
            "role": cast("_JSON", item["metric"]).get("role"),
            "bytes": int(float(cast("float", cast("list[object]", item["value"])[1]))),
        }
        for item in disk_result
    ]
    return {
        "schemaVersion": 1,
        "collectedAt": datetime.now(UTC).isoformat(),
        "nodes": nodes,
        "targets": target_summaries,
        "monitors": monitor_summary(monitors),
        "prometheus": prometheus_summaries,
        "metricDirectories": directories,
    }


def nonnegative(value: object) -> bool:
    """Return whether a value is a valid finite non-negative number."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )


def require(expected: object, message: str) -> None:
    """Enforce an invariant, failing with the given message."""
    if not expected:
        raise ValueError(message)


def node_errors(
    node: str,
    reservation: _JSON,
    inventory: _JSON,
    capacity: dict[str, dict[str, object]],
    now: float,
    maximum_age: object,
    fraction: object,
) -> list[str]:
    """Validate one node's observation and reservation; return error strings."""
    errors: list[str] = []
    nodes = cast("_JSON", inventory.get("nodes", {}))
    observed = cast("_JSON | None", nodes.get(node))
    if observed is None:
        errors.append(f"{node}: missing capacity observation")
        return errors
    keys = (
        "observedAt",
        "diskTotalBytes",
        "diskAvailableBytes",
        "memoryAvailableBytes",
    )
    if any(not nonnegative(observed.get(key)) for key in keys):
        errors.append(f"{node}: invalid capacity observation")
        return errors
    if observed["hostname"] != node:
        errors.append(f"{node}: SSH alias resolved to a different hostname")
    age = now - cast("float", observed["observedAt"])
    if age < -MAX_CLOCK_SKEW_SECONDS or age > cast("float", maximum_age):
        errors.append(f"{node}: stale or future capacity observation")
    components = cast("dict[str, object]", reservation["components"])
    values = [
        reservation[key]
        for key in (
            "minimumFreeBytes",
            "projectedAdditionalDiskBytes",
            "minimumAvailableMemoryBytes",
        )
    ] + list(components.values())
    if not components or any(not nonnegative(value) for value in values):
        message = f"{node}: invalid resource reservation"
        raise ValueError(message)
    disk_floor = max(
        cast("float", reservation["minimumFreeBytes"]),
        math.ceil(cast("float", observed["diskTotalBytes"]) * cast("float", fraction)),
    )
    disk_after = cast("float", observed["diskAvailableBytes"]) - cast(
        "float", reservation["projectedAdditionalDiskBytes"]
    )
    required_memory = sum(cast("list[float]", list(components.values()))) + cast(
        "float", reservation["minimumAvailableMemoryBytes"]
    )
    capacity_line = {
        "diskAfterPeakBytes": disk_after,
        "diskFloorBytes": disk_floor,
        "memoryAvailableBytes": observed["memoryAvailableBytes"],
        "memoryRequiredBytes": required_memory,
        "additionalComponentMemoryBytes": sum(cast("list[float]", list(components.values()))),
    }
    capacity[node] = capacity_line
    if disk_after < disk_floor:
        errors.append(f"{node}: projected disk space violates the reserve")
    if cast("float", observed["memoryAvailableBytes"]) < required_memory:
        errors.append(
            f"{node}: insufficient available memory for bounded component budgets and reserve"
        )
    return errors


def evaluate(policy: _JSON, inventory: _JSON, now: float | None = None) -> dict[str, object]:
    """Evaluate the inventory against the migration policy."""
    now_value = time.time() if now is None else now
    errors: list[str] = []
    capacity: dict[str, dict[str, object]] = {}
    require(
        all(
            [
                policy.get("schemaVersion") == 1,
                inventory.get("schemaVersion") == 1,
            ]
        ),
        "Unsupported migration policy or inventory version",
    )
    fraction = policy["minimumFreeFraction"]
    fraction_value = cast("float", fraction)
    require(
        nonnegative(fraction) and fraction_value >= MINIMUM_FREE_FRACTION and fraction_value < 1,
        "Free-space fraction must be at least 0.2 and less than 1",
    )
    maximum_age = policy["maximumObservationAgeSeconds"]
    maximum_age_value = cast("float", maximum_age)
    require(
        nonnegative(maximum_age) and 0 < maximum_age_value <= OBSERVATION_AGE_LIMIT_SECONDS,
        "Observation lifetime must be at most 900 seconds",
    )
    for node, reservation in cast("dict[str, _JSON]", policy["nodes"]).items():
        errors.extend(
            node_errors(
                node, reservation, inventory, capacity, now_value, maximum_age_value, fraction_value
            )
        )
    targets = cast("list[_JSON]", inventory.get("targets", []))
    if not targets:
        errors.append("No live scrape targets were inventoried")
    elif any(target.get("health") != "up" for target in targets):
        errors.append("Existing scrape targets are not all healthy")
    if not inventory.get("prometheus"):
        errors.append("Prometheus was not inventoried")
    errors.extend(
        f"Unverified prerequisite: {prerequisite}"
        for prerequisite in (
            "diskProjectionVerified",
            "backupVerified",
            "historyRoundtripVerified",
            "historySourceIntegrityVerified",
            "sourceRegistryVerified",
        )
        if policy.get(prerequisite) is not True
    )
    return {
        "schemaVersion": 1,
        "readyForCutover": not errors,
        "errors": errors,
        "capacity": capacity,
    }


def save(path: Path, document: object) -> None:
    """Write one JSON document to a fresh private file, failing if it exists."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        json.dump(document, stream, indent=2, allow_nan=False)
        stream.write("\n")


def main() -> int | None:
    """Collect or evaluate a migration inventory from CLI arguments."""
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["collect", "check"])
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY)
    parser.add_argument("--ssh-host", default="socrat-0")
    parser.add_argument("--inventory", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        policy = json.loads(args.policy.read_text())
        if args.command == "collect":
            document = collect(policy, args.ssh_host)
            save(args.output, document)
            print(f"Inventory saved to {args.output}")
            return 0
        if args.inventory is None:
            parser.error("check requires --inventory")
        result = evaluate(policy, json.loads(args.inventory.read_text()))
        save(args.output, result)
        print(json.dumps(result, indent=2))
        return 0 if result["readyForCutover"] else 1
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
