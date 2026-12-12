"""Summarize queue headroom over one bounded window; not a restart authorization.

Run on an agent with Python 3, or on the collector node with --cluster-pod-ip
using the current Ready pod IP. Does not read records or inspect queue files.
"""

import argparse
import ipaddress
import json
import re
import time
import urllib.request


def sample(opener, url, exporter):
    """Select only this exporter's aggregate series, rejecting ambiguous input."""
    result = {}
    with opener.open(url, timeout=4) as response:
        for raw in response:
            match = re.fullmatch(
                rb"otelcol_exporter_(queue_size|queue_capacity|sent_log_records|enqueue_failed_log_records)\{([^}]+)\} ([0-9.eE+\-]+)\s*",
                raw,
            )
            if not match or f'exporter="{exporter}"'.encode() not in match[2].split(
                b","
            ):
                continue
            key = match[1].decode()
            if key in result:
                raise ValueError("multiple matching series")
            result[key] = int(float(match[3]))
    if not {"queue_size", "queue_capacity", "sent_log_records"} <= result.keys():
        raise ValueError("missing required queue telemetry")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cluster-pod-ip", type=ipaddress.IPv4Address)
    args = parser.parse_args()
    host = args.cluster_pod_ip or "127.0.0.1"
    exporter = "otlp_http/loki" if args.cluster_pod_ip else "otlp/logs"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    rows = []
    for i in range(7):
        if i:
            time.sleep(10)
        rows.append(sample(opener, f"http://{host}:8888/metrics", exporter))
    cap = rows[0]["queue_capacity"]
    assert cap > 0 and all(
        r["queue_capacity"] == cap and 0 <= r["queue_size"] <= cap for r in rows
    )
    if any(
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
