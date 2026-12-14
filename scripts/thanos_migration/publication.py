"""Publish short-lived read-only check leases from independent observer evidence."""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .observer import Observation, RecoveryWindow

if TYPE_CHECKING:
    from collections.abc import Mapping


class LeasePublisher:
    """One trusted publisher per private run volume; the worker gets read-only access."""

    def __init__(self, directory: Path, run_id: str) -> None:
        """Begin closed even when restarting after a successful evaluation."""
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,30}[a-z0-9]", run_id) or directory.is_symlink():
            message = "invalid observation target"
            raise ValueError(message)
        self._directory = directory
        self._run_id = run_id
        self.deny()

    def _replace(self, *, healthy: bool, observed: float) -> None:
        with tempfile.NamedTemporaryFile(mode="w", dir=self._directory, delete=False) as handle:
            temporary = Path(handle.name)
            try:
                json.dump(
                    {"run_id": self._run_id, "healthy": healthy, "observed_at": observed},
                    handle,
                    allow_nan=False,
                )
                handle.flush()
                os.fchmod(handle.fileno(), 0o640)
                os.fsync(handle.fileno())
                temporary.replace(self._directory / "health.json")
            finally:
                temporary.unlink(missing_ok=True)

    def deny(self) -> None:
        """Forget all accumulated history and invalidate the current lease."""
        self._window = RecoveryWindow()
        self._replace(healthy=False, observed=0)

    def update(self, signals: Mapping[str, Observation]) -> bool:
        """Require continuous recovery and never renew from the time of publication."""
        sample = dict(signals)
        if not all(
            type(value) is Observation and type(value.observed_at) in (float, int)
            for value in sample.values()
        ):
            self.deny()
            return False
        ready = self._window.evaluate(sample, now=time.time(), monotonic=time.monotonic())
        oldest = min(value.observed_at for value in sample.values()) if ready else 0
        self._replace(healthy=ready, observed=oldest)
        return ready
