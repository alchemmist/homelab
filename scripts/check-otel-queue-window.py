"""Summarize queue headroom over one bounded window; not a restart authorization.

Run on an agent with Python 3, or on the collector node with --cluster-pod-ip
using the current Ready pod IP. Does not read records or inspect queue files.
"""

import argparse
import ipaddress
import json
import re
import subprocess
import time
import urllib.request


NATIVE_ENDPOINTS = {
    "dns": "otel-native-agent-ingress.cattle-monitoring-system.svc.cluster.local",
    "legacy": "10.250.0.1",
}


def invocation():
    """Reject inactive or unidentifiable host agent invocations."""
    value = subprocess.check_output(
        [
            "systemctl",
            "show",
            "homelab-otel-agent.service",
            "-p",
            "InvocationID",
            "--value",
        ],
        text=True,
        timeout=5,
    ).strip()
    if not re.fullmatch("[0-9a-f]{32}", value) or not int(value, 16):
        raise ValueError("missing agent invocation")
    return value


def sample(opener, url, exporter, endpoint=None):
    """Select only this exporter's aggregate series, rejecting ambiguous input."""
    result = {}
    with opener.open(url, timeout=4) as response:
        for raw in response:
            match = re.fullmatch(
                rb"otelcol_exporter_(queue_size|queue_capacity|sent_log_records|sent_metric_points|enqueue_failed_log_records)\{([^}]+)\} ([0-9.eE+\-]+)\s*",
                raw,
            )
            if not match:
                continue
            key = match[1].decode()
            labels = match[2].split(b",")
            target = exporter
            if key == "sent_metric_points":
                if not endpoint:
                    continue
                target = "otlp"
            if f'exporter="{target}"'.encode() not in labels:
                continue
            if (
                endpoint
                and key.startswith("sent_")
                and not (
                    f'server_address="{endpoint}"'.encode() in labels
                    and b'server_port="4317"' in labels
                )
            ):
                raise ValueError("unexpected export destination")
            if key in result:
                raise ValueError("multiple matching series")
            result[key] = int(float(match[3]))
    if not {"queue_size", "queue_capacity", "sent_log_records"} <= result.keys():
        raise ValueError("missing required queue telemetry")
    if endpoint and "sent_metric_points" not in result:
        raise ValueError("missing metrics export counter")
    return result


def native_progress(rows, endpoint):
    """Require both counters to advance without a reset in the same window."""
    for key in ("sent_metric_points", "sent_log_records"):
        if rows[-1][key] <= rows[0][key] or any(
            b[key] < a[key] for a, b in zip(rows, rows[1:])
        ):
            raise ValueError("export counter stalled or reset; discard window")
    return {
        "server_address": endpoint,
        "sent_metric_points_delta": rows[-1]["sent_metric_points"]
        - rows[0]["sent_metric_points"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--cluster-pod-ip", type=ipaddress.IPv4Address)
    mode.add_argument(
        "--native",
        choices=NATIVE_ENDPOINTS,
        help="Require agent destination and both signals advancing",
    )
    args = parser.parse_args()
    host = args.cluster_pod_ip or "127.0.0.1"
    exporter = "otlp_http/loki" if args.cluster_pod_ip else "otlp/logs"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    endpoint = NATIVE_ENDPOINTS.get(args.native)
    initial = invocation() if endpoint else None
    rows = []
    for i in range(7):
        if i:
            time.sleep(10)
        rows.append(sample(opener, f"http://{host}:8888/metrics", exporter, endpoint))
        if endpoint and invocation() != initial:
            raise ValueError("agent restarted; discard window")
    cap = rows[0]["queue_capacity"]
    if cap <= 0 or not all(
        r["queue_capacity"] == cap and 0 <= r["queue_size"] <= cap for r in rows
    ):
        raise ValueError("inconsistent queue capacity or size")
    extra = {}
    if endpoint:
        extra = native_progress(rows, endpoint)
    elif any(
        b["sent_log_records"] < a["sent_log_records"] for a, b in zip(rows, rows[1:])
    ):
        raise ValueError("export counter reset; discard window")
    failures = [r.get("enqueue_failed_log_records") for r in rows]
    visible = all(x is not None for x in failures)
    if visible and any(b < a for a, b in zip(failures, failures[1:])):
        raise ValueError("enqueue failure counter reset; discard window")
    print(
        json.dumps(
            {
                **extra,
                "exporter": exporter,
                "capacity_bytes": cap,
                "queue_samples_bytes": [r["queue_size"] for r in rows],
                "sent_records_delta": rows[-1]["sent_log_records"]
                - rows[0]["sent_log_records"],
                "enqueue_failure_counter_visible": visible,
                "enqueue_failed_records_delta": failures[-1] - failures[0]
                if visible
                else None,
            }
        )
    )


if __name__ == "__main__":
    main()
