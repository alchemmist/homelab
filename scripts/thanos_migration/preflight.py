"""Collect passive Socrat migration vetoes without opening either object store."""

from __future__ import annotations

import json
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import TYPE_CHECKING, cast

from .check_job import NAMESPACE
from .observer import MAX_GAP_SECONDS, RECOVERY_SECONDS, REQUIRED

if TYPE_CHECKING:
    from collections.abc import Callable

GIB = 1024**3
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
    checks = {"disk_budget": disk, "no_probe_failures": probes, "scheduled_reads": scheduled_reads}
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = dict(zip(checks, pool.map(_sample, checks.values()), strict=True))
    print(
        json.dumps(
            {"checks": results, "missing": sorted(REQUIRED - checks.keys()), "authorized": False},
            sort_keys=True,
        )
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
