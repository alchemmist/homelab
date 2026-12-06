#!/usr/bin/env python3
"""Bounded metadata-only retention observation through a local Prometheus port-forward.

Does not mutate the cluster, query log bodies, or assert infinite reliability.
"""

import argparse
import http.client
import json
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

QUERIES = {
    "targetUp": 'min(up{job="otel-loki",scrape_owner="otel-cluster"})',
    "sampleAgeSeconds": (
        "max(time() - "
        "timestamp(loki_compactor_apply_retention_last_successful_run_timestamp_seconds"
        '{job="otel-loki"}))'
    ),
    "lastSuccessAgeSeconds": (
        "max(time() - "
        'loki_compactor_apply_retention_last_successful_run_timestamp_seconds{job="otel-loki"})'
    ),
    "retentionSuccesses": (
        'sum(loki_compactor_apply_retention_operation_total{job="otel-loki",status="success"})'
    ),
    "retentionFailures": (
        'sum(loki_compactor_apply_retention_operation_total{job="otel-loki",status="failure"})'
    ),
    "markerFiles": (
        'sum(loki_boltdb_shipper_retention_sweeper_marker_files_current{job="otel-loki"})'
    ),
    "sweptMarkers": (
        'sum(loki_boltdb_shipper_retention_sweeper_marker_files_deleted_total{job="otel-loki"})'
    ),
    "processStart": 'min(process_start_time_seconds{job="otel-loki"})',
    "retentionAlerts": 'count(ALERTS{alertname=~"LokiRetention.*",alertstate="firing"})',
}
DAY_SECONDS = 86400
MIN_INTERVAL_SECONDS = 60


def sample(base: str) -> dict[str, object]:
    """Read one bounded metadata snapshot of the observed retention metrics."""
    metrics: dict[str, list[object]] = {}
    result: dict[str, object] = {
        "observedAtUnix": time.time(),
        "metadataOnly": True,
        "metrics": metrics,
    }
    for name, query in QUERIES.items():
        with urlopen(
            base.rstrip("/") + "/api/v1/query?" + urlencode({"query": query}),
            timeout=10,
        ) as response:
            value = json.load(response)
        if value.get("status") != "success":
            msg = "Prometheus query unsuccessful"
            raise ValueError(msg)
        metrics[name] = [row["value"] for row in value["data"]["result"]]
    return result


def main() -> None:
    """Observe metadata-only retention indicators for one bounded window."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--prometheus", default="http://127.0.0.1:18099")
    p.add_argument("--duration-seconds", type=int, default=86400)
    p.add_argument("--interval-seconds", type=int, default=300)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    duration_ok = 0 <= args.duration_seconds <= DAY_SECONDS
    if not duration_ok or args.interval_seconds < MIN_INTERVAL_SECONDS:
        p.error(
            f"duration must be 0..{DAY_SECONDS} "
            f"and interval at least {MIN_INTERVAL_SECONDS} seconds"
        )
    deadline = time.monotonic() + args.duration_seconds
    with args.output.open("x") as output:
        while True:
            try:
                row = sample(args.prometheus)
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                http.client.HTTPException,
            ) as error:
                row = {
                    "observedAtUnix": time.time(),
                    "errorType": type(error).__name__,
                    "metadataOnly": True,
                }
            line = json.dumps(row, separators=(",", ":")) + "\n"
            if output.tell() + len(line.encode()) > 2 * 1024 * 1024:
                msg = "2MiB observation budget reached"
                raise RuntimeError(msg)
            output.write(line)
            output.flush()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(args.interval_seconds, remaining))


if __name__ == "__main__":
    main()
