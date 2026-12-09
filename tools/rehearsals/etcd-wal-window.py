#!/usr/bin/env python3
"""Read two local etcd metric samples; no benchmark writes, raw peer IDs or credentials."""

import json
import math
import re
import socket
import time
import urllib.request


def sample() -> "tuple[dict[float, int], dict[str, float]]":
    """Sample one member's WAL fsync histogram and its process scalars."""
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
        "http://127.0.0.1:2381/metrics", timeout=5
    ) as response:
        lines = response.read().decode().splitlines()
    prefix = "etcd_disk_wal_fsync_duration_seconds"
    buckets = {}
    scalars = {}
    for line in lines:
        m = re.fullmatch(prefix + r'_bucket\{le="([^"]+)"\} ([\d.eE+-]+)', line)
        if m:
            buckets[float(m[1])] = int(float(m[2]))
            continue
        for key in (
            "process_start_time_seconds",
            "etcd_server_has_leader",
            "etcd_server_leader_changes_seen_total",
            prefix + "_count",
        ):
            if line.startswith(key + " "):
                scalars[key] = float(line.split()[1])
    if buckets[math.inf] != scalars[prefix + "_count"]:
        mismatch = "inconsistent histogram count"
        raise ValueError(mismatch)
    return buckets, scalars


def summarize(
    a: "tuple[dict[float, int], dict[str, float]]", b: "tuple[dict[float, int], dict[str, float]]"
) -> "dict[str, object]":
    """Fold two samples into the reviewed window summary."""
    x, s = a
    y, t = b
    if x.keys() != y.keys() or t["process_start_time_seconds"] != s["process_start_time_seconds"]:
        drifted = "changed process or bucket schema"
        raise ValueError(drifted)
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
        "p95_upper_ms": bound(0.95),
        "p99_upper_ms": bound(0.99),
        "max_upper_ms": bound(1),
        "leader_at_both_ends": s["etcd_server_has_leader"] == t["etcd_server_has_leader"] == 1,
        "leader_changes": t["etcd_server_leader_changes_seen_total"]
        - s["etcd_server_leader_changes_seen_total"],
    }


if __name__ == "__main__":
    host = socket.gethostname()
    assert host in ("socrat-0", "socrat-1", "socrat-2")
    start = time.monotonic()
    a = sample()
    time.sleep(60)
    b = sample()
    print(
        host,
        json.dumps({**summarize(a, b), "elapsed_s": round(time.monotonic() - start, 1)}),
    )
