#!/usr/bin/env python3
"""Read two local etcd metric samples; no benchmark writes, raw peer IDs or credentials."""

import json
import math
import re
import socket
import time
from decimal import Decimal, InvalidOperation
from http.client import OK, HTTPConnection

VOTERS = frozenset({"socrat-0", "socrat-2", "socrat-4"})
PROGRESS = (
    "etcd_server_proposals_committed_total",
    "etcd_server_proposals_applied_total",
    "etcd_server_proposals_failed_total",
)


def voter_hostname() -> str:
    """Require an exact local voter name."""
    host = socket.gethostname()
    if host not in VOTERS:
        msg = "not a current Socrat voter"
        raise ValueError(msg)
    return host


def local_metrics() -> list[str]:
    """Use only loopback, without proxies, redirects or host discovery."""
    voter_hostname()
    connection = HTTPConnection("127.0.0.1", 2381, timeout=5)
    try:
        connection.request("GET", "/metrics")
        with connection.getresponse() as response:
            if response.status != OK:
                msg = "local metrics unavailable"
                raise ValueError(msg)
            return response.read().decode().splitlines()
    finally:
        connection.close()


def parse_counter(raw: str) -> int:
    """Preserve integer increments even in scientific notation."""
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        msg = "invalid counter"
        raise ValueError(msg) from exc
    if not value.is_finite() or not 0 <= value < 2**64 or value != int(value):
        msg = "invalid counter"
        raise ValueError(msg)
    return int(value)


def sample() -> "tuple[dict[float, int], dict[str, float]]":
    """Sample one member's WAL fsync histogram and its process scalars."""
    lines = local_metrics()
    prefix = "etcd_disk_wal_fsync_duration_seconds"
    buckets = {}
    scalars: dict[str, float] = {}
    for line in lines:
        m = re.fullmatch(prefix + r'_bucket\{le="([^"]+)"\} ([\d.eE+-]+)', line)
        if m:
            upper = float(m[1])
            if upper in buckets:
                msg = "duplicate histogram boundary"
                raise ValueError(msg)
            buckets[upper] = parse_counter(m[2])
            continue
        for key in (
            "process_start_time_seconds",
            "etcd_server_has_leader",
            "etcd_server_leader_changes_seen_total",
            *PROGRESS,
            prefix + "_count",
        ):
            if line.startswith(key + " "):
                if key in scalars:
                    message = "duplicate voter scalar"
                    raise ValueError(message)
                raw = line.split()[1]
                scalars[key] = (
                    float(raw) if key == "process_start_time_seconds" else parse_counter(raw)
                )
    if buckets[math.inf] != scalars[prefix + "_count"]:
        mismatch = "inconsistent histogram count"
        raise ValueError(mismatch)
    return buckets, scalars


def summarize(
    a: "tuple[dict[float, int], dict[str, float]]",
    b: "tuple[dict[float, int], dict[str, float]]",
) -> "dict[str, object]":
    """Fold two samples into the reviewed window summary."""
    x, s = a
    y, t = b
    if x.keys() != y.keys() or t["process_start_time_seconds"] != s["process_start_time_seconds"]:
        drifted = "changed process or bucket schema"
        raise ValueError(drifted)
    counters = (*PROGRESS, "etcd_server_leader_changes_seen_total")
    if any(
        key not in s or key not in t or not (0 <= s[key] <= t[key] < math.inf) for key in counters
    ):
        msg = "counter reset or invalid progress sample"
        raise ValueError(msg)
    delta = {k: y[k] - x[k] for k in sorted(x)}
    values = list(delta.values())
    n = delta[math.inf]
    if not n or min(values) < 0 or values != sorted(values):
        invalid = "invalid or empty interval"
        raise ValueError(invalid)

    def bound(fraction: float) -> "float | str":
        """Pick the smallest bucket upper bound covering the requested fraction."""
        q = next(k for k in delta if delta[k] >= math.ceil(n * fraction))
        return round(q * 1000, 3) if math.isfinite(q) else "above-largest-finite-bucket"

    return {
        "observations": n,
        "committed_delta": int(t[PROGRESS[0]] - s[PROGRESS[0]]),
        "applied_delta": int(t[PROGRESS[1]] - s[PROGRESS[1]]),
        "failed_delta": int(t[PROGRESS[2]] - s[PROGRESS[2]]),
        "p95_upper_ms": bound(0.95),
        "p99_upper_ms": bound(0.99),
        "max_upper_ms": bound(1),
        "leader_at_both_ends": s["etcd_server_has_leader"] == t["etcd_server_has_leader"] == 1,
        "leader_changes": t["etcd_server_leader_changes_seen_total"]
        - s["etcd_server_leader_changes_seen_total"],
    }


def main() -> None:
    """Validate the host before starting the window."""
    try:
        host = voter_hostname()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    started_at = int(time.time())
    start = time.monotonic()
    a = sample()
    time.sleep(60)
    b = sample()
    print(
        host,
        json.dumps(
            {
                "start_unix": started_at,
                **summarize(a, b),
                "elapsed_s": round(time.monotonic() - start, 1),
            }
        ),
    )


if __name__ == "__main__":
    main()
