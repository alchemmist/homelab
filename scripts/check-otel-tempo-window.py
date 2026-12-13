"""Read sampler route and decision counters on socrat-0. Never authorizes a restart.

A flat input counter cannot exclude buffered senders or future late spans.
The counter gap is a diagnostic difference, not a count of lost traces.
A window needs a first and a second reading before any delta is meaningful.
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
from typing import cast

DNS = "otel-tempo.cattle-monitoring-system.svc.cluster.local"
UNIT = "homelab-otel-traces.service"
PREFIX = "otelcol_processor_tail_sampling_"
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


def parse(lines: list[bytes], address: str) -> dict[str, object]:
    """Fail closed on unknown route, missing series or ambiguous samples."""
    keys = {value: key for key, value in SERIES.items()}
    sent = (
        'otelcol_exporter_sent_spans{exporter="otlp/tempo",server_address="'
        + address
        + '",server_port="4317"}'
    )
    keys[sent] = "sent"
    keys.update({value: key for key, value in LATE_SERIES.items()})
    row: dict[str, object] = {}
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
    late = {key: row.pop(key) for key in LATE_SERIES if key in row}
    if len(row) != len(SERIES) + 1:
        msg = "incomplete sampler metrics"
        raise ValueError(msg)
    if late:
        late_summary(cast("dict[str, int]", late))
        row["late"] = late
    return row


def late_summary(values: dict[str, int]) -> dict[str, object]:
    """0.164.0 records integer seconds per late arrival, not a count of lost spans."""
    if set(values) != set(LATE_SERIES) or min(values.values()) < 0:
        msg = "incomplete or decreasing late-arrival histogram"
        raise ValueError(msg)
    zero, short, long, total, count, seconds = (values[key] for key in LATE_SERIES)
    if not zero <= short <= long <= total == count:
        msg = "inconsistent late-arrival buckets"
        raise ValueError(msg)
    small = short - zero
    medium = long - short
    large = count - long
    minimum = small + 6 * medium + 1001 * large
    maximum_without_large = 5 * small + 1000 * medium
    if seconds < minimum or (not large and seconds > maximum_without_large):
        msg = "inconsistent late-arrival sum"
        raise ValueError(msg)
    result: dict[str, object] = {"observations": count, "over_1000s": large}
    if large == 1:
        result["single_over_1000s_recorded_range"] = [
            max(1001, seconds - maximum_without_large),
            seconds - small - 6 * medium,
        ]
    return result


def late_window(rows: list[dict[str, object]]) -> "dict[str, object] | None":
    """Separate the invocation's history from activity within the sampled window."""
    if any("late" not in row for row in rows):
        return None
    for first, second in pairwise(rows):
        first_late = cast("dict[str, int]", first["late"])
        second_late = cast("dict[str, int]", second["late"])
        late_summary({key: second_late[key] - first_late[key] for key in LATE_SERIES})
    last = cast("dict[str, int]", rows[-1]["late"])
    first_row = cast("dict[str, int]", rows[0]["late"])
    return {
        "invocation": late_summary(dict(last)),
        "window": late_summary({key: last[key] - first_row[key] for key in LATE_SERIES}),
    }


def summarize(rows: list[dict[str, object]]) -> dict[str, object]:
    """Keep decision, input, and exporter evidence separate."""
    if len(rows) < MINIMUM_SAMPLES:
        msg = "short window"
        raise ValueError(msg)
    counters = [*SERIES, "sent"]
    counters.remove("queue")
    increments = [
        cast("int", b["accepted"]) - cast("int", a["accepted"]) for a, b in pairwise(rows)
    ]
    for a, b in pairwise(rows):
        if any(cast("int", b[key]) < cast("int", a[key]) for key in counters):
            msg = "counter reset"
            raise ValueError(msg)
    gaps = [
        cast("int", r["new"]) - cast("int", r["sampled"]) - cast("int", r["skipped"]) for r in rows
    ]
    delta = {key: cast("int", rows[-1][key]) - cast("int", rows[0][key]) for key in counters}
    return {
        "delta": delta,
        "late_arrivals": late_window(rows),
        "accepted_per_interval": increments,
        "peak_sampled_queue_bytes": max(cast("int", r["queue"]) for r in rows),
        "new_minus_decisions_range": [min(gaps), max(gaps)],
        "export_progress": bool(delta["sent"]),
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
    rows: list[dict[str, object]] = []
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
