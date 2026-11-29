"""Offline acceptance of bounded synthetic status-history samples.

A successful status alone is not freshness evidence. No network access occurs.
Times are numeric seconds on one caller-supplied clock; samples are ordered.
"""
import math


def accepts_advancing_history(samples, *, max_age=120, max_samples=32):
    """Require successful, recent, strictly advancing history at every sample.

    Each sample has observed_at, history_at and status (integer 1 means up).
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
    for sample in samples:
        if not isinstance(sample, dict):
            return False
        observed = sample.get('observed_at')
        history = sample.get('history_at')
        if (not number(observed) or not number(history)
                or type(sample.get('status')) is not int or sample['status'] != 1
                or not 0 <= observed - history <= max_age):
            return False
        if previous and (observed <= previous[0] or history <= previous[1]):
            return False
        previous = observed, history
    return True
