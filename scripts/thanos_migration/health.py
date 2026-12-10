"""Fail closed unless an independent observer renews an affirmative health lease."""

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Callable

MAX_LEASE_AGE_SECONDS = 10
INVALID_LEASE_CONFIGURATION = "invalid lease configuration"


def _as_seconds(value: object) -> float:
    """Narrow one observed JSON scalar through float(), raising as documented."""
    return float(cast("float | str | bytes", value))


class HealthLease:
    """Callable health gate: True only while a fresh matching affirmative lease exists."""

    def __init__(
        self,
        path: "str | Path",
        run_id: str,
        *,
        clock: "Callable[[], float]" = time.time,
        max_age: float = MAX_LEASE_AGE_SECONDS,
    ) -> None:
        """Bind the lease file, run identity and freshness budget for the gate."""
        if not run_id or not 0 < max_age <= MAX_LEASE_AGE_SECONDS:
            raise ValueError(INVALID_LEASE_CONFIGURATION)
        self.path = Path(path)
        self.run_id = run_id
        self.clock = clock
        self.max_age = max_age

    def __call__(self) -> bool:
        """Return True only while the observed lease is fresh, matching and affirmative."""
        try:
            lease = cast("dict[str, object]", json.loads(self.path.read_bytes()))
            age = self.clock() - _as_seconds(lease["observed_at"])
            return (
                lease["run_id"] == self.run_id
                and lease["healthy"] is True
                and 0 <= age < self.max_age
            )
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            return False
