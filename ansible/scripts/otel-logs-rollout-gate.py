#!/usr/bin/env python3
"""Root-run local host gate; no log bodies or environment values are printed.

The health comparison uses two fresh post-restart samples, because
cumulative counters reset on restart.
"""

import contextlib
import json
import os
import shlex
import subprocess
import sys
import time
import urllib.request
from collections.abc import Mapping
from pathlib import Path

UNIT = "homelab-otel-agent.service"
QUEUE_CAPACITY_SCALE = 0.5
QUEUE_GROWTH_SCALE = 0.01
RESTART_SAMPLE_SECONDS = 40


def metrics() -> dict[str, float]:
    """Scrape the local collector metrics endpoint and return its sample values."""
    with urllib.request.urlopen("http://127.0.0.1:8888/metrics", timeout=10) as response:
        text = response.read().decode()
    result: dict[str, float] = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        key, value = line.rsplit(" ", 1)
        with contextlib.suppress(ValueError):
            result[key] = float(value)
    return result


def total(data: Mapping[str, float], prefix: str) -> float:
    """Sum one counter across its plain and _total-suffixed metric names."""
    base = prefix.removesuffix("_total")
    aliases = {base, base + "_total"}
    names = aliases.intersection(k.split("{")[0] for k in data)
    if len(names) > 1:
        raise ValueError("Ambiguous counter metric suffix: " + base)
    return float(sum(v for k, v in data.items() if k.split("{")[0] in names))


if __name__ != "__main__":
    pass
elif sys.argv[1] == "validate":
    environment = os.environ.copy()
    values = subprocess.check_output(
        ["systemctl", "show", UNIT, "--property=Environment", "--value"], text=True
    )
    environment.update(dict(v.split("=", 1) for v in shlex.split(values)))
    environment["OTEL_TLS_DIR"] = "/var/lib/homelab-otel/tls"
    outcome = subprocess.run(
        [
            "/usr/local/lib/homelab-otel/otelcol-contrib",
            "validate",
            "--config=" + sys.argv[2],
        ],
        env=environment,
        capture_output=True,
        check=False,
    )
    print(json.dumps({"configValidated": outcome.returncode == 0}))
    sys.exit(outcome.returncode)
elif sys.argv[1] == "baseline":
    baseline_path = Path(sys.argv[2])
    with baseline_path.open("w") as output:
        json.dump(metrics(), output)
    baseline_path.chmod(0o600)
elif sys.argv[1] == "health":
    first = metrics()
    time.sleep(RESTART_SAMPLE_SECONDS)
    last = metrics()
    sent_metric_points = total(last, "otelcol_exporter_sent_metric_points_total") - total(
        first, "otelcol_exporter_sent_metric_points_total"
    )
    sent_log_records = total(last, "otelcol_exporter_sent_log_records_total") - total(
        first, "otelcol_exporter_sent_log_records_total"
    )
    failed_logs_delta = total(last, "otelcol_exporter_send_failed_log_records_total") - total(
        first, "otelcol_exporter_send_failed_log_records_total"
    )
    refused_logs_delta = total(last, "otelcol_receiver_refused_log_records") - total(
        first, "otelcol_receiver_refused_log_records"
    )
    enqueue_failed_logs_delta = total(last, "otelcol_exporter_enqueue_failed_log_records") - total(
        first, "otelcol_exporter_enqueue_failed_log_records"
    )
    queue_start = total(first, "otelcol_exporter_queue_size")
    queue_size = total(last, "otelcol_exporter_queue_size")
    queue_capacity = total(last, "otelcol_exporter_queue_capacity")
    active = (
        subprocess.run(["systemctl", "is-active", "--quiet", UNIT], check=False).returncode == 0
    )
    queue_growth = queue_size - queue_start
    report: dict[str, object] = {
        "freshMetrics": True,
        "otelcol_exporter_sent_metric_points_total": sent_metric_points,
        "otelcol_exporter_sent_log_records_total": sent_log_records,
        "failedLogsDelta": failed_logs_delta,
        "refusedLogsDelta": refused_logs_delta,
        "enqueueFailedLogsDelta": enqueue_failed_logs_delta,
        "queueStart": queue_start,
        "queueSize": queue_size,
        "queueCapacity": queue_capacity,
        "active": active,
        "queueGrowth": queue_growth,
    }
    ok = (
        active
        and failed_logs_delta == 0
        and refused_logs_delta == 0
        and enqueue_failed_logs_delta == 0
        and sent_metric_points > 0
        and sent_log_records > 0
        and queue_size < max(queue_capacity, 1) * QUEUE_CAPACITY_SCALE
        and queue_growth < max(queue_capacity, 1) * QUEUE_GROWTH_SCALE
    )
    report["passed"] = bool(ok)
    print(json.dumps(report, sort_keys=True))
    sys.exit(0 if ok else 1)
