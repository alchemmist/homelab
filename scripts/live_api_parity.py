"""Compare three hours of actual HTTP recordings with strict Thanos queries."""

import json
import math
import time
from enum import StrEnum
from http.client import OK, HTTPConnection
from urllib.parse import urlencode

METRIC = "socrat:apiserver_requests_by_code:rate2m"
RAW = 'rate(apiserver_request_total{job="apiserver"}[2m])'
FILTER = 'code=~"[1-5][0-9]{2}"'
STEP = 30
SPAN = 10800
FIRST_FIXED_MS = 1797415976878
MAX_AGE = 60
Points = dict[tuple[str, int], float]


class Source(StrEnum):
    """Fixed in-cluster query endpoints for the recent recording window."""

    THANOS = "thanos-query"
    PROMETHEUS = "kube-prometheus-stack-prometheus"


def classes(expr: str) -> str:
    """Keep non-HTTP codes out of the class panel only."""
    return "sum by (class) (label_replace(" + expr + ', "class", "$1", "code", "([1-5])[0-9]{2}"))'


def query(expr: str, label: str, *, source: Source = Source.THANOS, **params: float) -> Points:
    """Read one strict matrix without redirects, retries or partial responses."""
    endpoint = "query_range" if "step" in params else "query"
    args = urlencode({"query": expr, "partial_response": "false", **params})
    conn = HTTPConnection(source.value, 9090, timeout=10)
    try:
        conn.request("GET", f"/api/v1/{endpoint}?{args}")
        with conn.getresponse() as response:
            if response.status != OK:
                raise ValueError
            body = json.load(response)
    finally:
        conn.close()
    if (
        body["status"] != "success"
        or body.get("warnings")
        or body.get("infos")
        or body["data"]["resultType"] != "matrix"
    ):
        raise ValueError
    points: Points = {}
    for row in body["data"]["result"]:
        for stamp, raw in row["values"]:
            key = row["metric"][label], round(stamp * 1000)
            value = float(raw)
            if key in points or not math.isfinite(value) or value < 0:
                raise ValueError
            points[key] = value
    if not points:
        raise ValueError
    return points


def differences(actual: Points, expected: Points) -> int:
    """Count differing samples and missing keys in both directions."""
    return len(actual.keys() ^ expected.keys()) + sum(
        not math.isclose(actual[k], expected[k], abs_tol=1e-10)
        for k in actual.keys() & expected.keys()
    )


def compare(actual: Points, expected: Points) -> None:
    """Reject absent, extra and different samples, including missing zeroes."""
    if differences(actual, expected):
        raise ValueError


def verify_codes(recorded: Points, window: dict[str, float]) -> None:
    """Separate rule-time differences from disagreements between raw query engines."""
    expr = "sum by(code)(" + RAW + ")"
    local = query(expr, "code", source=Source.PROMETHEUS, **window)
    remote = query(expr, "code", source=Source.THANOS, **window)
    counts = {
        "recorded_vs_prometheus": differences(recorded, local),
        "recorded_vs_thanos": differences(recorded, remote),
        "prometheus_vs_thanos": differences(local, remote),
    }
    if any(counts.values()):
        raise ValueError(json.dumps(counts, sort_keys=True))


def check() -> dict[str, int]:
    """Check real timestamps before spending any raw query budget."""
    latest = max(t for _, t in query(METRIC + "[2m]", "code"))
    end = latest / 1000
    start = end - SPAN
    if latest - SPAN * 1000 < FIRST_FIXED_MS:
        msg = "Waiting for three hours after the API rule offset change"
        raise ValueError(msg)
    if not 0 <= time.time() - end <= MAX_AGE:
        raise ValueError
    recorded = query(f"{METRIC}[{SPAN + 1}s]", "code", time=end)
    if {t for code, t in recorded if code == "200"} != set(
        range(latest - SPAN * 1000, latest + 1, STEP * 1000)
    ):
        raise ValueError
    window = {"start": start, "end": end, "step": float(STEP)}
    verify_codes(recorded, window)
    grouped = query(classes(METRIC + "{" + FILTER + "}"), "class", source=Source.THANOS, **window)
    compare(
        grouped,
        query(
            classes(RAW.replace('"}', '",' + FILTER + "}")), "class", source=Source.THANOS, **window
        ),
    )
    return {"end_ms": latest, "codes": len(recorded), "classes": len(grouped)}


if __name__ == "__main__":
    print(json.dumps(check()))
