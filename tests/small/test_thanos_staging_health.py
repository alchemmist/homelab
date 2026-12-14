"""Exercise fail-closed staging with concurrently active readers."""

import io
import json
import math
import threading
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, override
from unittest.mock import Mock

import pytest

from scripts.thanos_migration.health import MAX_LEASE_AGE_SECONDS, HealthLease
from scripts.thanos_migration.stage import Response, stage

if TYPE_CHECKING:
    from collections.abc import Iterator


GATE_CLOCK = 100


def test_lease_denies_stale_future_or_unknown(tmp_path: Path) -> None:
    path = tmp_path / "health"
    gate = HealthLease(path, "run", clock=lambda: GATE_CLOCK)
    assert not gate()
    for value in (b"{", b"null", b"{}"):
        path.write_bytes(value)
        assert not gate()
    for run, timestamp, healthy, expected in (
        ("run", GATE_CLOCK - 1, True, True),
        ("run", GATE_CLOCK - MAX_LEASE_AGE_SECONDS, True, False),
        ("run", GATE_CLOCK + 1, True, False),
        ("other", GATE_CLOCK - 1, True, False),
        ("run", GATE_CLOCK - 1, False, False),
    ):
        path.write_text(json.dumps({"run_id": run, "observed_at": timestamp, "healthy": healthy}))
        assert gate() is expected


def test_both_workers_stop_before_publish(tmp_path: Path) -> None:
    path = tmp_path / "health"
    path.write_text(json.dumps({"run_id": "run", "observed_at": GATE_CLOCK - 1, "healthy": True}))
    gate = HealthLease(path, "run", clock=lambda: GATE_CLOCK)
    barrier = threading.Barrier(2, timeout=4)
    keys = [f"01M9841ZC2K9EPK1WHACK9WMPX/chunks/{i:06d}" for i in range(3)]
    opened: list[str] = []

    class Body(io.BytesIO):
        """Staged body whose first read removes the health lease mid-stream."""

        headers: Mapping[str, str] = {"ETag": "tag"}

        @override
        def read(self, size: "int | None" = None) -> bytes:
            barrier.wait()
            path.unlink(missing_ok=True)
            return super().read(size)

    @contextmanager
    def get(key: str, _etag: str) -> "Iterator[Response]":
        opened.append(key)
        with Body(b"x") as body:
            yield body

    with pytest.raises(RuntimeError, match="paused"):
        list(stage(tmp_path, dict.fromkeys(keys, (1, "tag")), get, gate))
    assert sorted(opened) == keys[:2]
    assert not any(p.is_file() for p in (tmp_path / "objects").rglob("*"))


@pytest.mark.parametrize("rate", [math.nan, math.inf, -math.inf, 0.0, -1.0])
def test_invalid_rate_fails_before_staging(tmp_path: Path, rate: float) -> None:
    """A nonfinite or nonpositive rate must not open the store or create a lock."""
    get = Mock()
    gate = Mock()
    with pytest.raises(ValueError, match="invalid rate"):
        list(stage(tmp_path, {}, get, gate, rate=rate))
    get.assert_not_called()
    gate.assert_not_called()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "payload",
    [
        '{"run_id":"run","observed_at":1,"healthy":false,"healthy":true}',
        '{"run_id":"other","run_id":"run","observed_at":1,"healthy":true}',
        '{"run_id":"run","observed_at":20,"observed_at":1,"healthy":true}',
        '{"run_id":"run","observed_at":"1","healthy":true}',
        '{"run_id":"run","observed_at":true,"healthy":true}',
        '{"run_id":"run","observed_at":1,"healthy":true,"veto":true}',
        '{"run_id":"run","observed_at":1,"healthy":1}',
        '{"run_id":"run","observed_at":NaN,"healthy":true}',
        "[" * 2000 + "]" * 2000,
    ],
)
def test_ambiguous_leases_never_authorize(tmp_path: Path, payload: str) -> None:
    path = tmp_path / "health"
    path.write_text(payload)
    assert not HealthLease(path, "run", clock=lambda: 2)()
