"""Offline acceptance of bounded synthetic status-history samples.

A successful status alone is not freshness evidence. No network access occurs.
Times are numeric seconds on one caller-supplied clock; samples are ordered.
"""
import math
from datetime import datetime


def accepts_advancing_history(samples, *, max_age=120, max_samples=32):
    """Require successful, recent, strictly advancing history at every sample.

    Each sample has observed_at plus either history_at and status (integer 1
    means up), or endpoint: a public Gatus endpoint-status object with key and
    results (RFC3339 timestamp and boolean success). Do not mix representations.
    This tests evidence only, not independence of an ingress or its backend.
    """
    def number(value):
        return type(value) in (int, float) and math.isfinite(value)

    if not number(max_age) or max_age < 0:
        return False
    if type(max_samples) is not int or not 2 <= max_samples <= 1024:
        return False
    if not isinstance(samples, (list, tuple)) or not 2 <= len(samples) <= max_samples:
        return False
    previous = None
    endpoint = None
    source_shape = None
    for sample in samples:
        if not isinstance(sample, dict):
            return False
        observed = sample.get('observed_at')
        history = sample.get('history_at')
        status = sample.get('status')
        # Public Gatus endpoint statuses contain key and results, not a single
        # ordered timestamp. Select by timestamp, never by array position.
        raw = 'endpoint' in sample
        if source_shape is not None and raw != source_shape:
            return False
        source_shape = raw
        if raw:
            payload = sample['endpoint']
            if not isinstance(payload, dict):
                return False
            key = payload.get('key')
            results = payload.get('results')
            if not isinstance(key, str) or not key or (endpoint is not None and key != endpoint):
                return False
            endpoint = key
            if not isinstance(results, list) or not results:
                return False
            parsed = {}
            for result in results:
                if not isinstance(result, dict) or type(result.get('success')) is not bool:
                    return False
                try:
                    timestamp = datetime.fromisoformat(result['timestamp'].replace('Z', '+00:00'))
                    if timestamp.tzinfo is None:
                        return False
                    when = timestamp.timestamp()
                except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                    return False
                if not number(observed) or not number(when) or when > observed:
                    return False
                if when in parsed and parsed[when] != result['success']:
                    return False
                parsed[when] = result['success']
            history = max(parsed)
            status = int(parsed[history])
        if (not number(observed) or not number(history)
                or type(status) is not int or status != 1
                or not 0 <= observed - history <= max_age):
            return False
        if previous and (observed <= previous[0] or history <= previous[1]):
            return False
        previous = observed, history
    return True
