#!/usr/bin/env python3
"""Read-only, metadata-only logging acceptance. No range/log-stream API calls.

Needs cluster Service DNS. On qualified hosts use the unit-private resolver;
see docs/observability/logging/logging-coverage-acceptance.md.
"""

import argparse
import concurrent.futures
import http.client
import json
import math
import re
import ssl
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import TypedDict, cast, override

LOKI = "https://otel-loki.cattle-monitoring-system.svc.cluster.local:3100"
SAFE = re.compile(r"[A-Za-z0-9_.@:-]{1,253}")
SEVERITIES = {"trace", "debug", "info", "warn", "error", "fatal", "unknown"}
LABELS = {
    "k8s_namespace_name",
    "audit_pod",
    "audit_container",
    "host_name",
    "service_name",
    "severity",
    "audit_unit",
}
GROUP = ",".join(sorted(LABELS))
MAX_SERIES = 10_000
BODY_BUDGET = 8 * 1024 * 1024


class Observation(TypedDict):
    """One aggregated metadata point with its validated labels."""

    labels: dict[str, object]
    count: float


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keep the native client certificate scoped to the selected Service."""

    @override
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """Reject redirects, including POST-to-GET rewrites."""
        return None


def _mapping(value: object) -> dict[str, object]:
    """Narrow one JSON value to its mapping."""
    return cast("dict[str, object]", value)


def _mappings(value: object) -> list[dict[str, object]]:
    """Narrow one JSON value to its list of mappings."""
    return cast("list[dict[str, object]]", value)


def query(selector: str, window: int) -> str:
    """Build one bounded Loki metadata aggregation for the reviewed labels.

    Structured metadata is extracted before aggregation, without
    returning any log lines.
    """
    label_format = (
        ' | label_format audit_pod="{{.k8s_pod_name}}", '
        'audit_container="{{.k8s_container_name}}", '
        'audit_unit="{{.systemd_unit}}" ['
    )
    return (
        "sum by (" + GROUP + ") (count_over_time(" + selector + label_format + str(window) + "s]))"
    )


def validate(document: object) -> list[Observation]:
    """Reject unsafe or partial metadata responses before any classification."""
    doc = _mapping(document)
    if (
        doc.get("status") != "success"
        or doc.get("warnings")
        or _mapping(doc.get("data", {})).get("resultType") != "vector"
    ):
        msg = "Invalid or partial metadata response"
        raise ValueError(msg)
    points = _mappings(_mapping(doc["data"])["result"])
    if len(points) > MAX_SERIES:
        msg = "Series budget exceeded"
        raise ValueError(msg)
    clean: list[Observation] = []
    for point in points:
        labels = _mapping(point["metric"])
        if any(
            k not in LABELS or not isinstance(v, str) or (v and not SAFE.fullmatch(v))
            for k, v in labels.items()
        ):
            msg = "Unsafe metadata"
            raise ValueError(msg)
        count = float(cast("tuple[object, float]", point["value"])[1])
        if not math.isfinite(count) or count < 0:
            msg = "Invalid count"
            raise ValueError(msg)
        clean.append({"labels": labels, "count": count})
    return clean


def inventory(
    pods: object, workloads: object, hosts: list[dict[str, object]]
) -> list[dict[str, object]]:
    """Assemble the full coverage denominator from pods, controllers and hosts.

    Controllers without pods must not disappear from the coverage
    denominator.
    """
    sources: list[dict[str, object]] = []
    for pod in _mappings(_mapping(pods).get("items", [])):
        meta, spec = _mapping(pod["metadata"]), _mapping(pod["spec"])
        for kind in ("containers", "initContainers", "ephemeralContainers"):
            sources.extend(
                {
                    "kind": "container",
                    "namespace": meta["namespace"],
                    "pod": meta["name"],
                    "container": container["name"],
                    "containerType": kind,
                    "exists": True,
                    "emission": "unknown",
                    "phase": _mapping(pod.get("status", {})).get("phase", "Unknown"),
                }
                for container in _mappings(spec.get(kind, []))
            )
    sources.extend(
        {
            "kind": "workload",
            "namespace": _mapping(obj["metadata"])["namespace"],
            "name": _mapping(obj["metadata"])["name"],
            "workloadKind": obj["kind"],
            "exists": True,
            "emission": "unknown",
        }
        for obj in _mappings(_mapping(workloads).get("items", []))
    )
    for host in hosts:
        if set(host) - {"host", "unit", "exists", "emission"} or not all(
            SAFE.fullmatch(cast("str", host[k])) for k in ("host", "unit")
        ):
            msg = "Invalid host registry"
            raise ValueError(msg)
        if host.get("exists") is not None and type(host["exists"]) is not bool:
            msg = "Invalid existence attestation"
            raise ValueError(msg)
        if host.get("emission", "unknown") not in {"unknown", "expected", "silent"}:
            msg = "Invalid emission expectation"
            raise ValueError(msg)
        sources.append(
            dict(
                host,
                kind="host",
                exists=host.get("exists", None),
                emission=host.get("emission", "unknown"),
            )
        )
    return sources


def host_registry(snapshots: object) -> list[dict[str, object]]:
    """Normalize reviewed Ansible service_facts snapshots, never infer emission.

    Input: [{"host": canonical_host_name, "services": ansible_facts.services}].
    State/status are deliberately not emission evidence, even for running units.
    """
    registry = []
    seen = set()
    for snapshot in _mappings(snapshots):
        host: object = snapshot["host"]
        if not isinstance(host, str) or not SAFE.fullmatch(host):
            msg = "Invalid inventory host"
            raise ValueError(msg)
        for unit, facts in _mapping(snapshot["services"]).items():
            if _mapping(facts).get("source") != "systemd" or not unit.endswith(".service"):
                continue
            if not SAFE.fullmatch(unit) or (host, unit) in seen:
                msg = "Invalid or duplicate inventory unit"
                raise ValueError(msg)
            seen.add((host, unit))
            registry.append({"host": host, "unit": unit, "exists": True, "emission": "unknown"})
    return registry


def canonical_identity(source: dict[str, object], labels: dict[str, object]) -> bool:
    """Decide whether one observed point carries its canonical identity labels.

    Host unit attribution may use either structured systemd_unit or a
    legacy service_name.
    """
    required: tuple[str, ...] = ("host_name", "service_name")
    if source["kind"] == "container":
        required += ("k8s_namespace_name", "audit_pod", "audit_container")
    elif source["kind"] != "host":
        return False
    return (
        matches(source, labels)
        and all(labels.get(k) for k in required)
        and labels.get("severity") in SEVERITIES
    )


def matches(source: dict[str, object], labels: dict[str, object]) -> bool:
    """Report whether one observed point belongs to the given source."""
    if source["kind"] == "container":
        return all(
            labels.get(k) == source[v]
            for k, v in [
                ("k8s_namespace_name", "namespace"),
                ("audit_pod", "pod"),
                ("audit_container", "container"),
            ]
        )
    if source["kind"] == "host":
        return labels.get("host_name") == source["host"] and source["unit"] in (
            labels.get("audit_unit"),
            labels.get("service_name"),
        )
    return False


def assess(
    sources: list[dict[str, object]],
    recent: list[Observation],
    hour: list[Observation],
) -> list[dict[str, object]]:
    """Classify every source against fresh and one-hour observation windows.

    No logs cannot prove silence, absence, or a broken collector, so
    workloads map to "exists" in that case.
    """
    rows = []
    for source in sources:
        fresh = [p for p in recent if p["count"] > 0 and matches(source, p["labels"])]
        older = [p for p in hour if p["count"] > 0 and matches(source, p["labels"])]
        canonical = [p for p in fresh if canonical_identity(source, p["labels"])]
        row = dict(
            source,
            emits=True if fresh else None,
            fresh=bool(fresh),
            deliveredInHour=bool(older),
            canonical=bool(fresh) and len(canonical) == len(fresh),
            legacyObserved=len(canonical) < len(fresh),
        )
        row["status"] = (
            ("verified" if canonical and len(canonical) == len(fresh) else "emits")
            if fresh
            else ("silent" if source.get("emission") == "silent" else "unknown")
        )
        if source["kind"] == "workload":
            row["status"] = "exists"
        rows.append(row)
    return rows


def kubectl(resource: str) -> dict[str, object]:
    """Read one kind of cluster resource list via the read-only kubectl client."""
    result = subprocess.run(
        [
            "kubectl",
            "get",
            resource,
            "--all-namespaces",
            "-o",
            "json",
            "--request-timeout=15s",
        ],
        capture_output=True,
        timeout=20,
        check=False,
    )
    if result.returncode:
        msg = "Read-only inventory request failed"
        raise ValueError(msg)
    return cast("dict[str, object]", json.loads(result.stdout))


def selectors(selector: str, partition: bool) -> list[str]:
    """Split each logical query by indexed host, retaining unmatched and absent hosts."""
    if not partition:
        return [selector]
    names = [f"socrat-{n}" for n in range(6)]
    filters = [f'host_name="{host}"' for host in names]
    filters.append('host_name!~"' + "|".join(names) + '"')
    return [selector[:-1] + "," + match + "}" for match in filters]


def fetch(
    base: str,
    context: ssl.SSLContext,
    selector: str,
    window: int,
    *,
    at: float | None = None,
    partition: bool = False,
) -> list[Observation]:
    """Bound the entire logical query, including all optional partitions."""
    timestamp = time.time() if at is None else at
    opener = urllib.request.build_opener(
        NoRedirect(), urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context)
    )
    remaining = BODY_BUDGET
    rows: list[Observation] = []
    for subset in selectors(selector, partition):
        url = (
            base
            + "/loki/api/v1/query?"
            + urllib.parse.urlencode({"query": query(subset, window), "time": timestamp})
        )
        with opener.open(url, timeout=15) as response:
            body = response.read(remaining + 1)
        remaining -= len(body)
        if remaining < 0:
            msg = "Response budget exceeded"
            raise ValueError(msg)
        rows.extend(validate(json.loads(body)))
        if len(rows) > MAX_SERIES:
            msg = "Combined series budget exceeded"
            raise ValueError(msg)
    return rows


def main() -> None:
    """Run the metadata-only acceptance and write its gate report.

    Four logical queries run with at most two concurrent requests,
    with no retries. On failure, exception text, HTTP errors and
    kubectl stderr may contain sensitive data, so the process exits
    without emitting any raw response or credential details.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    hosts = parser.add_mutually_exclusive_group(required=True)
    hosts.add_argument(
        "--hosts",
        type=Path,
        help="Explicit JSON host/unit expectations; [] means none inventoried",
    )
    hosts.add_argument(
        "--host-inventory",
        type=Path,
        help="Reviewed JSON host/service_facts snapshots; all emission expectations remain unknown",
    )
    parser.add_argument("--tls-dir", type=Path, default=Path("/var/lib/homelab-otel/tls"))
    parser.add_argument("--loki", default=LOKI)
    parser.add_argument(
        "--partition-by-host",
        action="store_true",
        help="Use seven disjoint selectors per window and source class (28 requests total)",
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"https://[A-Za-z0-9.:-]+", args.loki):
        parser.error("Loki must be an HTTPS origin without credentials, path or query")
    try:
        registry = (
            json.loads(args.hosts.read_text())
            if args.hosts
            else host_registry(json.loads(args.host_inventory.read_text()))
        )
        sources = inventory(
            kubectl("pods"),
            kubectl("deployments,statefulsets,daemonsets,jobs,cronjobs"),
            registry,
        )
        context = ssl.create_default_context(cafile=str(args.tls_dir / "ca.crt"))
        context.load_cert_chain(str(args.tls_dir / "client.crt"), str(args.tls_dir / "client.key"))
        jobs: list[tuple[str, int]] = [
            (selector, seconds)
            for seconds in (600, 3600)
            for selector in ('{k8s_namespace_name!=""}', '{host_name!=""}')
        ]
        observed = time.time()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(
                pool.map(
                    lambda job: fetch(
                        args.loki,
                        context,
                        *job,
                        at=observed,
                        partition=args.partition_by_host,
                    ),
                    jobs,
                )
            )
        rows = assess(sources, results[0] + results[1], results[2] + results[3])
        report = {
            "observedAtUnix": observed,
            "partitionedByHost": args.partition_by_host,
            "freshWindowSeconds": 600,
            "historyWindowSeconds": 3600,
            "logBodiesFetchedOrSaved": False,
            "sources": rows,
            "restartCheck": "not_run",
            "rotationCheck": "not_run",
            "fullCoverageAccepted": False,
            "hostInventoryComplete": False,
        }
        with args.output.open("x", opener=lambda p, f: __import__("os").open(p, f, 0o600)) as out:
            json.dump(report, out, indent=2)
            out.write("\n")
        print(
            json.dumps(
                {
                    "sources": len(rows),
                    "verified": sum(r["status"] == "verified" for r in rows),
                    "acceptance": "manual gates remain",
                }
            )
        )
    except (
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        OSError,
        subprocess.SubprocessError,
        http.client.HTTPException,
    ):
        parser.exit(2, "Coverage check failed; no raw response or credential details emitted.\n")


if __name__ == "__main__":
    main()
