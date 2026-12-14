"""Evaluate independent migration vetoes without writing or renewing a worker lease."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

REQUIRED = frozenset(
    {
        "auth",
        "grafana_query",
        "alert_receipt",
        "pg",
        "etcd",
        "vpn",
        "api_write",
        "disk_budget",
        "no_probe_failures",
    }
)
MAX_GAP_SECONDS = 8
RECOVERY_SECONDS = 30 * 60


@dataclass(frozen=True)
class Observation:
    """Result and actual UTC epoch timestamp of one independent measurement."""

    healthy: bool
    observed_at: float

    def fresh(self, now: float) -> bool:
        """Reject unknown, stale, future and non-finite observations."""
        return self.healthy is True and 0 <= now - self.observed_at <= MAX_GAP_SECONDS


class RecoveryWindow:
    """Require a continuous healthy interval for one run, never across process restarts."""

    def __init__(self) -> None:
        """Start closed, with no inherited observation history."""
        self._start: tuple[float, float] | None = None
        self._last: tuple[float, float] | None = None

    def evaluate(self, signals: Mapping[str, Observation], *, now: float, monotonic: float) -> bool:
        """Reset on any veto, timing discontinuity, missing or unexpected input."""
        if (
            not math.isfinite(now)
            or not math.isfinite(monotonic)
            or signals.keys() != REQUIRED
            or not all(value.fresh(now) for value in signals.values())
        ):
            self._start = self._last = None
            return False
        if self._last is not None:
            wall, tick = self._last
            if not (0 < now - wall <= MAX_GAP_SECONDS and 0 < monotonic - tick <= MAX_GAP_SECONDS):
                self._start = None
        self._last = now, monotonic
        if self._start is None:
            self._start = self._last
        started_at, started_tick = self._start
        return min(now - started_at, monotonic - started_tick) >= RECOVERY_SECONDS
