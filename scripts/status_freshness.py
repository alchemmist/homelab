"""Offline acceptance of bounded synthetic status-history samples.

A successful status alone is not freshness evidence. No network access occurs.
Times are numeric seconds on one caller-supplied clock; samples are ordered.
"""

import math
from datetime import datetime
from typing import cast

MIN_SAMPLES = 2
MAX_SAMPLES = 1024
STATUS_UP = 1


def _finite(value: object) -> "float | None":
    """Return the exact finite numeric view of a value, or None."""
    if type(value) not in (int, float):
        return None
    number = cast("float", value)
    return number if math.isfinite(number) else None


def _params(
    samples: object, max_age: object, max_samples: object
) -> "tuple[float, list[object]] | None":
    """Return the bounded sample list and age limit, or None when invalid."""
    age = _finite(max_age)
    if age is None or age < 0:
        return None
    if type(max_samples) is not int:
        return None
    bounds = max_samples
    if not isinstance(samples, (list, tuple)):
        return None
    ordered = list(samples)
    if not MIN_SAMPLES <= len(ordered) <= bounds or not MIN_SAMPLES <= bounds <= MAX_SAMPLES:
        return None
    return age, ordered


def _parse_result(result: object, observed: float) -> "tuple[float, bool] | None":
    """Return one Gatus result as a finite timestamp and success flag."""
    if not isinstance(result, dict) or type(result.get("success")) is not bool:
        return None
    try:
        timestamp = datetime.fromisoformat(result["timestamp"])
        if timestamp.tzinfo is None:
            return None
        when = _finite(timestamp.timestamp())
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return None
    return None if when is None or when > observed else (when, cast("bool", result["success"]))


def _gatus_history(
    sample: "dict[str, object]", state: "dict[str, object]", observed: float
) -> "float | None":
    """Return the newest accepted history second from a Gatus endpoint sample."""
    payload = sample["endpoint"]
    if not isinstance(payload, dict):
        return None
    key = payload.get("key")
    known_endpoint: object = state.get("endpoint")
    if (
        not isinstance(key, str)
        or not key
        or (known_endpoint is not None and key != known_endpoint)
    ):
        return None
    state["endpoint"] = key
    results = payload.get("results")
    if not isinstance(results, list) or not results:
        return None
    parsed: dict[float, bool] = {}
    for result in results:
        view = _parse_result(result, observed)
        if view is None:
            return None
        when, success = view
        if when in parsed and parsed[when] != success:
            return None
        parsed[when] = success
    newest = max(parsed)
    return newest if int(parsed[newest]) == STATUS_UP else None


def _shape_mismatch(state: "dict[str, object]", *, raw: bool) -> bool:
    """Return whether this representation differs from the sample before it."""
    known_shape: object = state.get("shape")
    state["shape"] = raw
    return known_shape is not None and known_shape != raw


def _flat_history(sample: "dict[str, object]") -> "float | None":
    """Return the accepted history second of a flat history sample."""
    history = _finite(sample.get("history_at"))
    status: object = sample.get("status")
    up = type(status) is int and status == STATUS_UP
    return history if up and history is not None else None


def _sample_seconds(
    sample: object,
    state: "dict[str, object]",
    previous: "tuple[float, float] | None",
    max_age: float,
) -> "tuple[float, float] | None":
    """Return observed and history seconds for one ordered sample, or None."""
    if not isinstance(sample, dict):
        return None
    observed = _finite(sample.get("observed_at"))
    if observed is None:
        return None
    raw = "endpoint" in sample
    if _shape_mismatch(state, raw=raw):
        return None
    history = _gatus_history(sample, state, observed) if raw else _flat_history(sample)
    if history is None:
        return None
    window_ok = 0 <= observed - history <= max_age
    ordered_ok = previous is None or (observed > previous[0] and history > previous[1])
    return (observed, history) if window_ok and ordered_ok else None


def accepts_advancing_history(
    samples: object, *, max_age: object = 120, max_samples: object = 32
) -> bool:
    """Require successful, recent, strictly advancing history at every sample.

    Each sample has observed_at plus either history_at and status (integer 1
    means up), or endpoint: a public Gatus endpoint-status object with key and
    results (RFC3339 timestamp and boolean success). Do not mix representations.
    This tests evidence only, not independence of an ingress or its backend.
    """
    bounded = _params(samples, max_age, max_samples)
    if bounded is None:
        return False
    max_seconds, ordered = bounded
    state: dict[str, object] = {}
    previous: tuple[float, float] | None = None
    for sample in ordered:
        previous = _sample_seconds(sample, state, previous, max_seconds)
        if previous is None:
            return False
    return True
