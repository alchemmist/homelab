"""Summarize one fixed quarter-hour of raw scheduled probe samples offline."""

import json
import math
import sys
from collections import Counter, defaultdict
from http import HTTPStatus
from itertools import pairwise
from pathlib import Path
from typing import TypedDict

import yaml

VALUES = Path(__file__).resolve().parents[1] / "charts/monitoring-k3s/values.yaml"
SUCCESS = "probe_success"
DNS = "probe_dns_lookup_time_seconds"
HTTP = "probe_http_status_code"
TRANSFER = "probe_http_duration_seconds"


MAX_HTTP = 599
SLOW = 2.5
MIN_STEP = 2.5
MAX_STEP = 7.5
EXPORTERS = 2
EXPECTED = 180
Samples = dict[tuple[str, str], dict[float, dict[str, float]]]


class Series(TypedDict):
    """Raw Prometheus range samples."""

    metric: dict[str, str]
    values: list[tuple[float, str]]


class Matrix(TypedDict):
    """Instant query returning a range vector."""

    resultType: str
    result: list[Series]


class Payload(TypedDict):
    """Prometheus API response."""

    status: str
    data: Matrix


class Report(TypedDict):
    """Coverage and diagnostic counters without target URLs."""

    end: int
    coverage: bool
    gaps: list[list[str]]
    exporters: dict[str, dict[str, Counter[str]]]


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def _join(payload: Payload, end: int, catalog: dict[str, dict[str, str]]) -> Samples:
    if (
        payload["status"] != "success"
        or payload.get("warnings")
        or payload["data"]["resultType"] != "matrix"
    ):
        message = "INCOMPLETE_QUERY"
        raise ValueError(message)
    samples: dict[tuple[str, str], dict[float, dict[str, float]]] = defaultdict(
        lambda: defaultdict(dict)
    )
    seen: set[tuple[str, str, str]] = set()
    for series in payload["data"]["result"]:
        m = series["metric"]
        pod, service, name = m["pod"], m["service_id"], m["__name__"]
        if (
            not _text(pod)
            or m["job"] != "service-probes"
            or catalog[service]["url"] != m["instance"]
        ):
            message = "TARGET_MISMATCH"
            raise ValueError(message)
        required = (
            {SUCCESS, DNS}
            if catalog[service]["module"] == "tcp_connect"
            else {SUCCESS, DNS, HTTP, TRANSFER}
        )
        if name not in required or (name == TRANSFER and m["phase"] != "transfer"):
            message = "UNEXPECTED_METRIC"
            raise ValueError(message)
        identity = (pod, service, name)
        if identity in seen or not series["values"]:
            message = "INVALID_SERIES"
            raise ValueError(message)
        seen.add(identity)
        for timestamp, raw in series["values"]:
            if not _text(raw) or isinstance(timestamp, bool):
                message = "INVALID_SAMPLE"
                raise ValueError(message)
            value = float(raw)
            if (
                not end - 900 < timestamp <= end
                or not math.isfinite(value)
                or value < 0
                or (name == SUCCESS and value not in (0, 1))
                or (
                    name == HTTP
                    and (
                        not value.is_integer()
                        or (value != 0 and not HTTPStatus.CONTINUE <= value <= MAX_HTTP)
                    )
                )
            ):
                message = "INVALID_SAMPLE"
                raise ValueError(message)
            record = samples[pod, service][timestamp]
            if name in record:
                message = "DUPLICATE_SAMPLE"
                raise ValueError(message)
            record[name] = value
    return samples


def _complete(rows: dict[float, dict[str, float]], end: int, *, tcp: bool) -> bool:
    times = sorted(rows)
    if len(times) != EXPECTED or times[0] - (end - 900) > MAX_STEP or end - times[-1] > MAX_STEP:
        return False
    if any(not MIN_STEP <= b - a <= MAX_STEP for a, b in pairwise(times)):
        return False
    for row in rows.values():
        if SUCCESS not in row or DNS not in row:
            return False
        if not tcp and (
            HTTP not in row or (TRANSFER not in row and (row[HTTP] != 0 or row[SUCCESS] != 0))
        ):
            return False
    return True


def summarize(payload: Payload, end: int, targets: list[dict[str, str]]) -> Report:
    """Reject ambiguous joins; report observed failures separately from coverage."""
    catalog = {row["id"]: row for row in targets}
    if not catalog or len(catalog) != len(targets):
        message = "AMBIGUOUS_CATALOG"
        raise ValueError(message)
    samples = _join(payload, end, catalog)
    pods = sorted({pod for pod, _ in samples})
    gaps = []
    report: dict[str, dict[str, Counter[str]]] = {}
    for pod in pods:
        groups: dict[str, Counter[str]] = defaultdict(Counter)
        report[pod] = groups
        for service, target in catalog.items():
            rows = samples[pod, service]
            if not _complete(rows, end, tcp=target["module"] == "tcp_connect"):
                gaps.append([pod, service])
            group = (
                service
                if service in {"status", "lms"}
                else "edge"
                if service.startswith("edge-")
                else "internal"
            )
            counts = groups[group]
            for row in rows.values():
                if SUCCESS not in row:
                    continue
                counts["observed"] += 1
                slow = row.get(DNS, 0) > SLOW
                counts["slow_lookup"] += int(slow)
                if not row[SUCCESS]:
                    counts["failed"] += 1
                    counts["failed_slow_lookup"] += int(slow)
                    zero = row.get(HTTP) == 0
                    ok = row.get(HTTP) == HTTPStatus.OK
                    long_transfer = row.get(TRANSFER, 0) > 1
                    counts["failed_http_zero"] += int(zero)
                    counts["failed_http_zero_slow_lookup"] += int(zero and slow)
                    counts["failed_http_200"] += int(ok)
                    counts["failed_transfer_over_1s"] += int(long_transfer)
                    counts["failed_http_200_transfer_over_1s"] += int(ok and long_transfer)
    return {
        "end": end,
        "coverage": len(pods) == EXPORTERS and not gaps,
        "gaps": gaps,
        "exporters": report,
    }


def main() -> int:
    """Exit 2 for incomplete coverage, 1 for observed failures, 0 otherwise."""
    try:
        result = summarize(
            json.load(sys.stdin),
            int(sys.argv[1]),
            yaml.safe_load(VALUES.read_text())["serviceProbes"]["targets"],
        )
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError):
        print("Invalid probe window", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    if not result["coverage"]:
        return 2
    return int(any(c["failed"] for groups in result["exporters"].values() for c in groups.values()))


if __name__ == "__main__":
    sys.exit(main())
