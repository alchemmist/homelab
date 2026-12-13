"""Read sampler route and decision counters on socrat-0. Never authorizes a restart.

A flat input counter cannot exclude buffered senders or future late spans.
The counter gap is a diagnostic difference, not a count of lost traces.

Constant semantics: MINIMUM_SAMPLES is the smallest number of readings that makes
a delta meaningful, because a window needs a first and a second reading before any
difference between them can be compared.
"""

import argparse
import ipaddress
import json
import re
import subprocess
import time
import urllib.request
from decimal import Decimal

DNS = "otel-tempo.cattle-monitoring-system.svc.cluster.local"
UNIT = "homelab-otel-traces.service"
PREFIX = "otelcol_processor_tail_sampling_"
MINIMUM_SAMPLES = 2
SERIES = {
    "accepted": 'otelcol_receiver_accepted_spans{receiver="otlp",transport="grpc"}',
    "refused": 'otelcol_receiver_refused_spans{receiver="otlp",transport="grpc"}',
    "queue": 'otelcol_exporter_queue_size{data_type="traces",exporter="otlp/tempo"}',
    "new": PREFIX + "new_trace_id_received",
    "sampled": PREFIX + 'global_count_traces_sampled{decision="sampled",sampled="true"}',
    "skipped": PREFIX + 'global_count_traces_sampled{decision="not_sampled",sampled="false"}',
    "early": PREFIX + "sampling_trace_dropped_too_early",
    "errors": PREFIX + "sampling_policy_evaluation_error",
}


def invocation():
    """Require the same active sampler before and after each read."""
    state = subprocess.check_output(
        ["systemctl", "show", UNIT, "-p", "ActiveState,InvocationID"],
        text=True,
        timeout=5,
    )
    fields = dict(line.split("=", 1) for line in state.splitlines())
    ident = fields["InvocationID"]
    if (
        fields["ActiveState"] != "active"
        or not re.fullmatch("[0-9a-f]{32}", ident)
        or not int(ident, 16)
    ):
        raise ValueError("sampler not active or missing invocation")
    return ident


def parse(lines, address):
    """Fail closed on unknown route, missing series or ambiguous samples."""
    keys = {value: key for key, value in SERIES.items()}
    sent = (
        'otelcol_exporter_sent_spans{exporter="otlp/tempo",server_address="'
        + address
        + '",server_port="4317"}'
    )
    keys[sent] = "sent"
    row = {}
    for raw in lines:
        name, _, value = raw.decode().strip().partition(" ")
        if (
            name.startswith("otelcol_exporter_sent_spans{")
            and 'exporter="otlp/tempo"' in name
            and name != sent
        ):
            raise ValueError("unexpected Tempo destination")
        if name not in keys:
            continue
        number = Decimal(value)
        key = keys[name]
        if key in row or not number.is_finite() or number < 0 or number != int(number):
            raise ValueError(f"invalid or duplicate {key}")
        row[key] = int(number)
    if len(row) != len(keys):
        raise ValueError("incomplete sampler metrics")
    return row


def summarize(rows):
    """Keep decision, input, and exporter evidence separate."""
    if len(rows) < MINIMUM_SAMPLES:
        raise ValueError("short window")
    counters = [*SERIES, "sent"]
    counters.remove("queue")
    increments = [b["accepted"] - a["accepted"] for a, b in zip(rows, rows[1:])]
    for a, b in zip(rows, rows[1:]):
        if any(b[key] < a[key] for key in counters):
            raise ValueError("counter reset")
    gaps = [r["new"] - r["sampled"] - r["skipped"] for r in rows]
    delta = {key: rows[-1][key] - rows[0][key] for key in counters}
    return {
        "delta": delta,
        "accepted_per_interval": increments,
        "peak_sampled_queue_bytes": max(r["queue"] for r in rows),
        "new_minus_decisions_range": [min(gaps), max(gaps)],
        "export_progress": delta["sent"] > 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--dns", action="store_true")
    group.add_argument("--legacy-ip", type=ipaddress.IPv4Address)
    args = parser.parse_args()
    address = DNS if args.dns else str(args.legacy_ip)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    initial = invocation()
    rows = []
    start = time.monotonic()
    for i in range(15):
        if i:
            time.sleep(5)
        with opener.open("http://10.250.0.1:8888/metrics", timeout=4) as response:
            rows.append(parse(response, address))
        if invocation() != initial:
            raise ValueError("sampler restarted")
    print(
        json.dumps(
            {
                "address": address,
                "seconds": round(time.monotonic() - start, 1),
                **summarize(rows),
            }
        )
    )


if __name__ == "__main__":
    main()
