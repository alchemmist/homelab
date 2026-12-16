"""Collect passive Socrat migration vetoes without opening either object store."""

from __future__ import annotations

import json
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import TYPE_CHECKING, cast
from urllib.parse import urlencode

from .check_job import NAMESPACE
from .observer import MAX_GAP_SECONDS, RECOVERY_SECONDS, REQUIRED

if TYPE_CHECKING:
    from collections.abc import Callable

GIB = 1024**3
PG_INSTANCES = 3
SOURCE_FLOOR = 120 * GIB
WATCHED = ("authentik-server-", "public-web-grafana-proxy-", "pg-critical-", "netbird-relay-")
CRONS = ("thanos-cascade", "thanos-hour-inventory")


def _get(*args: str) -> dict[str, object]:
    raw = subprocess.check_output(
        ["kubectl", "--context", "Socrat", "--request-timeout=4s", "get", *args],
        timeout=6,
        stderr=subprocess.DEVNULL,
    )
    data: object = json.loads(raw)
    if not isinstance(data, dict):
        raise TypeError
    return data


def _age(stamp: str, now: float) -> float:
    observed = datetime.fromisoformat(stamp)
    if observed.tzinfo is None:
        raise ValueError
    return now - observed.timestamp()


def disk() -> bool:
    """Keep the conservative observer floor; reject stale kubelet samples."""
    node = cast(
        "dict[str,object]", _get("--raw", "/api/v1/nodes/socrat-1/proxy/stats/summary")["node"]
    )
    fs = cast("dict[str,object]", node["fs"])
    available = fs["availableBytes"]
    return (
        node["nodeName"] == "socrat-1"
        and type(available) is int
        and available >= SOURCE_FLOOR
        and 0 <= _age(str(fs["time"]), time.time()) <= MAX_GAP_SECONDS
    )


def probes() -> bool:
    """Use the last occurrence, not creation time, of aggregated failure events."""
    result = _get("--raw", "/api/v1/events?fieldSelector=reason%3DUnhealthy")
    if result.get("kind") != "EventList":
        return False
    metadata = cast("dict[str,object]", result["metadata"])
    items = result["items"]
    if (
        metadata.get("continue")
        or not metadata.get("resourceVersion")
        or not isinstance(items, list)
    ):
        return False
    now = time.time()
    for event in items:
        if not event["involvedObject"]["name"].startswith(WATCHED):
            continue
        stamp = (
            (event.get("series") or {}).get("lastObservedTime")
            or event.get("lastTimestamp")
            or event["eventTime"]
        )
        if _age(stamp, now) <= RECOVERY_SECONDS:
            return False
    return True


def scheduled_reads() -> bool:
    """Do not trust a past success when a later scheduled run failed or is pending."""
    result = _get("cronjobs", *CRONS, "-n", NAMESPACE, "-o", "json")
    rows = cast("list[dict[str,dict[str,str]]]", result["items"])
    if {r["metadata"]["name"] for r in rows} != set(CRONS):
        return False
    now = time.time()
    for row in rows:
        status = row["status"]
        age = _age(status["lastScheduleTime"], now)
        limit = 3900 if row["metadata"]["name"] == CRONS[0] else 1200
        if (
            status.get("active")
            or row["spec"].get("suspend")
            or not 0 <= _age(status["lastSuccessfulTime"], now) <= age <= limit
        ):
            return False
    return True


def _count(value: object, expected: int) -> bool:
    return type(value) is int and value == expected


def _deployed(expected: dict[str, int]) -> bool:
    result = _get("deployments", *expected, "-n", "identity", "-o", "json")
    rows = result.get("items", [result])
    if not isinstance(rows, list) or len(rows) != len(expected):
        return False
    seen = set()
    for row in rows:
        meta, status = row["metadata"], row["status"]
        name = meta["name"]
        generation = meta["generation"]
        if (
            meta["namespace"] != "identity"
            or meta.get("deletionTimestamp")
            or name not in expected
            or type(generation) is not int
            or generation < 1
            or not _count(status["observedGeneration"], generation)
            or not _count(row["spec"]["replicas"], expected[name])
            or not all(
                _count(status[field], expected[name])
                for field in ("replicas", "availableReplicas", "updatedReplicas", "readyReplicas")
            )
        ):
            return False
        seen.add(name)
    return seen == expected.keys()


def database_status() -> bool:
    """Check CNPG topology and conditions, not SQL availability or replication lag."""
    cluster = _get("clusters.postgresql.cnpg.io", "pg-critical", "-n", "postgres", "-o", "json")
    meta = cast("dict[str,object]", cluster["metadata"])
    spec = cast("dict[str,object]", cluster["spec"])
    status = cast("dict[str,object]", cluster["status"])
    groups = status["instancesStatus"]
    if not isinstance(groups, dict):
        return False
    conditions = cast("list[dict[str,str]]", status["conditions"])
    required = {"Initialized", "ConsistentSystemID", "Ready", "ContinuousArchiving"}
    healthy: object = groups["healthy"]
    return (
        meta["name"] == "pg-critical"
        and meta["namespace"] == "postgres"
        and not meta.get("deletionTimestamp")
        and all(
            _count(value, PG_INSTANCES)
            for value in (spec["instances"], status["instances"], status["readyInstances"])
        )
        and groups.keys() == {"healthy"}
        and isinstance(healthy, list)
        and all(isinstance(name, str) and name.startswith("pg-critical-") for name in healthy)
        and len(healthy) == len(set(healthy)) == PG_INSTANCES
        and status["currentPrimary"] == status["targetPrimary"] in healthy
        and required <= {item["type"] for item in conditions if item["status"] == "True"}
        and all(item["status"] == "True" for item in conditions if item["type"] in required)
    )


VOTERS = frozenset({"socrat-0", "socrat-2", "socrat-4"})
MAX_PEER_SECONDS = 0.25
PROM_API = (
    f"/api/v1/namespaces/{NAMESPACE}/services/"
    "http:kube-prometheus-stack-prometheus:9090/proxy/api/v1/query?"
)
PEER_QUERY = """
(timestamp(etcd_server_id{job="kube-etcd"}) and (etcd_server_id{job="kube-etcd"} == 1))
or
(
 histogram_quantile(0.99,
   sum by(node,To,le)(rate(etcd_network_peer_round_trip_time_seconds_bucket{job="kube-etcd"}[5m]))
 )
 and on(node,To)
 (min by(node,To)(
    timestamp(etcd_network_peer_round_trip_time_seconds_bucket{job="kube-etcd"})
 ) >= time()-8)
)
"""


STREAM_FLOOR = (15 + 4 * 5) * GIB
HOUR_SECONDS = 3600
HISTORY_GAP = 20
POINT_FIELDS = 2
STREAM_HISTORY = (
    'node_filesystem_avail_bytes{job="node-exporter",instance="192.168.0.24:9100",'
    'mountpoint="/",fstype="ext4",device="/dev/nvme0n1p5"}[1h]'
)


def _history_safe(rows: list[object], evaluated: float, now: float, available: int) -> bool:
    previous = evaluated - HOUR_SECONDS
    peak = 0
    for point in rows:
        if not isinstance(point, list) or len(point) != POINT_FIELDS:
            return False
        stamp, raw = point
        if (
            type(stamp) not in (int, float)
            or stamp > evaluated
            or not 0 < stamp - previous <= HISTORY_GAP
            or not isinstance(raw, str)
            or not re.fullmatch("[0-9]+", raw)
        ):
            return False
        previous = stamp
        free = int(raw)
        peak = max(peak, free)
        if free < STREAM_FLOOR or peak - free >= GIB:
            return False
    return 0 <= now - previous <= MAX_GAP_SECONDS and peak - available < GIB


def comparison_disk() -> bool:
    """Check S1 headroom only for the S5 one-object streaming comparison."""
    evaluated = time.time()
    result = _get("--raw", PROM_API + urlencode({"query": STREAM_HISTORY, "time": evaluated}))
    if result.get("status") != "success" or result.get("warnings") or result.get("infos"):
        return False
    data = cast("dict[str,object]", result["data"])
    rows = data["result"]
    if data["resultType"] != "matrix" or not isinstance(rows, list) or len(rows) != 1:
        return False
    history = rows[0]["values"]
    node = cast(
        "dict[str,object]", _get("--raw", "/api/v1/nodes/socrat-1/proxy/stats/summary")["node"]
    )
    fs = cast("dict[str,object]", node["fs"])
    free = fs["availableBytes"]
    now = time.time()
    return (
        node["nodeName"] == "socrat-1"
        and type(free) is int
        and free >= STREAM_FLOOR
        and 0 <= _age(str(fs["time"]), now) <= MAX_GAP_SECONDS
        and isinstance(history, list)
        and 0 <= now - evaluated <= MAX_GAP_SECONDS
        and _history_safe(history, evaluated, now, free)
    )


def peer_latency() -> bool:
    """Require fresh identities and bounded p99 on every directed current voter path."""
    result = _get("--raw", PROM_API + urlencode({"query": PEER_QUERY}))
    if result.get("status") != "success" or result.get("warnings") or result.get("infos"):
        return False
    data = cast("dict[str,object]", result["data"])
    rows = data["result"]
    if data["resultType"] != "vector" or not isinstance(rows, list):
        return False
    now = time.time()
    ids: dict[str, str] = {}
    paths: dict[tuple[str, str], float] = {}
    for row in rows:
        labels = row["metric"]
        node = labels["node"]
        stamp, value = row["value"]
        if (
            node not in VOTERS
            or not 0 <= now - float(stamp) <= MAX_GAP_SECONDS
            or not isinstance(value, str)
        ):
            return False
        if "server_id" in labels:
            if (
                node in ids
                or not re.fullmatch("[a-f0-9]{1,16}", labels["server_id"])
                or not 0 <= now - float(value) <= MAX_GAP_SECONDS
            ):
                return False
            ids[node] = labels["server_id"]
        else:
            pair = (node, labels["To"])
            if pair in paths:
                return False
            paths[pair] = float(value)
    return (
        ids.keys() == VOTERS
        and len(set(ids.values())) == len(VOTERS)
        and all(
            0 <= paths.get((src, ids[dst]), -1) < MAX_PEER_SECONDS
            for src in VOTERS
            for dst in VOTERS
            if src != dst
        )
    )


def _sample(check: Callable[[], bool]) -> bool:
    started = time.monotonic()
    try:
        return check() is True and time.monotonic() - started <= MAX_GAP_SECONDS
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
        subprocess.SubprocessError,
    ):
        return False


def main() -> int:
    """Print redacted vetoes, never a lease or an affirmative authorization."""
    checks = {
        "disk_budget": disk,
        "no_probe_failures": probes,
        "scheduled_reads": scheduled_reads,
        "cnpg_status": database_status,
        "etcd_peer_latency": peer_latency,
        "authentik_replicas": lambda: _deployed({"authentik-server": 3}),
        "relay_replicas": lambda: _deployed({"netbird-relay-home": 1, "netbird-relay-vps": 1}),
    }
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = dict(zip(checks, pool.map(_sample, checks.values()), strict=True))
    print(
        json.dumps(
            {
                "comparison_source_disk_only": _sample(comparison_disk),
                "checks": results,
                "missing": sorted(REQUIRED - checks.keys()),
                "authorized": False,
            },
            sort_keys=True,
        )
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
