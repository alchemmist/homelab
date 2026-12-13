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

DNS = "otel-tempo.cattle-monitoring-system.svc.cluster.local"
UNIT = "homelab-otel-traces.service"
PREFIX = "otelcol_processor_tail_sampling_"
# A window needs a first and a second reading before any delta is meaningful.
MINIMUM_SAMPLES = 2
LATE_PREFIX = PREFIX + "sampling_late_span_age"
LATE_SERIES = {
    "zero": LATE_PREFIX + '_bucket{le="0"}',
    "short": LATE_PREFIX + '_bucket{le="5"}',
    "long": LATE_PREFIX + '_bucket{le="1000"}',
    "all": LATE_PREFIX + '_bucket{le="+Inf"}',
    "count": LATE_PREFIX + "_count",
    "seconds": LATE_PREFIX + "_sum",
}
SERIES = {
    "accepted": 'otelcol_receiver_accepted_spans{receiver="otlp",transport="grpc"}',
    "refused": 'otelcol_receiver_refused_spans{receiver="otlp",transport="grpc"}',
    "queue": 'otelcol_exporter_queue_size{data_type="traces",exporter="otlp/tempo"}',
    "new": PREFIX + "new_trace_id_received",
    "sampled": PREFIX
    + 'global_count_traces_sampled{decision="sampled",sampled="true"}',
    "skipped": PREFIX
    + 'global_count_traces_sampled{decision="not_sampled",sampled="false"}',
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
    keys.update({value: key for key, value in LATE_SERIES.items()})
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
    late = {key: row.pop(key) for key in LATE_SERIES if key in row}
    if len(row) != len(SERIES) + 1:
        raise ValueError("incomplete sampler metrics")
    if late:
        late_summary(late)
        row["late"] = late
    return row


def late_summary(values):
    """0.164.0 records integer seconds per late arrival, not a count of lost spans."""
    if set(values) != set(LATE_SERIES) or min(values.values()) < 0:
        raise ValueError("incomplete or decreasing late-arrival histogram")
    zero, short, long, total, count, seconds = (values[key] for key in LATE_SERIES)
    if not zero <= short <= long <= total == count:
        raise ValueError("inconsistent late-arrival buckets")
    small = short - zero
    medium = long - short
    large = count - long
    minimum = small + 6 * medium + 1001 * large
    maximum_without_large = 5 * small + 1000 * medium
    if seconds < minimum or (not large and seconds > maximum_without_large):
        raise ValueError("inconsistent late-arrival sum")
    result = {"observations": count, "over_1000s": large}
    if large == 1:
        result["single_over_1000s_recorded_range"] = [
            max(1001, seconds - maximum_without_large), seconds - small - 6 * medium
        ]
    return result


def late_window(rows):
    """Separate the invocation's history from activity within the sampled window."""
    if any("late" not in row for row in rows):
        return None
    for a, b in zip(rows, rows[1:]):
        late_summary({key: b["late"][key] - a["late"][key] for key in LATE_SERIES})
    return {
        "invocation": late_summary(rows[-1]["late"]),
        "window": late_summary({key: rows[-1]["late"][key] - rows[0]["late"][key] for key in LATE_SERIES}),
    }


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
        "late_arrivals": late_window(rows),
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
