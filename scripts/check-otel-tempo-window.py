"""Read sampler route and decision counters on socrat-0. Never authorizes a restart.

A flat input counter cannot exclude buffered senders or future late spans.
The counter gap is a diagnostic difference, not a count of lost traces.
"""

import argparse
import ipaddress
import json
import re
import subprocess
import time
import urllib.request
from decimal import Decimal
from itertools import pairwise

DNS = "otel-tempo.cattle-monitoring-system.svc.cluster.local"
UNIT = "homelab-otel-traces.service"
PREFIX = "otelcol_processor_tail_sampling_"
# A window needs a first and a second reading before any delta is meaningful.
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


def invocation() -> str:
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
        msg = "sampler not active or missing invocation"
        raise ValueError(msg)
    return ident


def parse(lines: list[bytes], address: str) -> dict[str, int]:
    """Fail closed on unknown route, missing series or ambiguous samples."""
    keys = {value: key for key, value in SERIES.items()}
    sent = (
        'otelcol_exporter_sent_spans{exporter="otlp/tempo",server_address="'
        + address
        + '",server_port="4317"}'
    )
    keys[sent] = "sent"
    row: dict[str, int] = {}
    for raw in lines:
        name, _, value = raw.decode().strip().partition(" ")
        if (
            name.startswith("otelcol_exporter_sent_spans{")
            and 'exporter="otlp/tempo"' in name
            and name != sent
        ):
            msg = "unexpected Tempo destination"
            raise ValueError(msg)
        if name not in keys:
            continue
        number = Decimal(value)
        key = keys[name]
        if key in row or not number.is_finite() or number < 0 or number != int(number):
            msg = f"invalid or duplicate {key}"
            raise ValueError(msg)
        row[key] = int(number)
    if len(row) != len(keys):
        msg = "incomplete sampler metrics"
        raise ValueError(msg)
    return row


def summarize(rows: list[dict[str, int]]) -> dict[str, object]:
    """Keep decision, input, and exporter evidence separate."""
    if len(rows) < MINIMUM_SAMPLES:
        msg = "short window"
        raise ValueError(msg)
    counters = [*SERIES, "sent"]
    counters.remove("queue")
    increments = [b["accepted"] - a["accepted"] for a, b in pairwise(rows)]
    for a, b in pairwise(rows):
        if any(b[key] < a[key] for key in counters):
            msg = "counter reset"
            raise ValueError(msg)
    gaps = [r["new"] - r["sampled"] - r["skipped"] for r in rows]
    delta = {key: rows[-1][key] - rows[0][key] for key in counters}
    return {
        "delta": delta,
        "accepted_per_interval": increments,
        "peak_sampled_queue_bytes": max(r["queue"] for r in rows),
        "new_minus_decisions_range": [min(gaps), max(gaps)],
        "export_progress": delta["sent"] > 0,
    }


def main() -> None:
    """Summarize the sampler window and emit the verdict."""
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--dns", action="store_true")
    group.add_argument("--legacy-ip", type=ipaddress.IPv4Address)
    args = parser.parse_args()
    address = DNS if args.dns else str(args.legacy_ip)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    initial = invocation()
    rows: list[dict[str, int]] = []
    start = time.monotonic()
    for i in range(15):
        if i:
            time.sleep(5)
        with opener.open("http://10.250.0.1:8888/metrics", timeout=4) as response:
            rows.append(parse(response, address))
        if invocation() != initial:
            msg = "sampler restarted"
            raise ValueError(msg)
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
