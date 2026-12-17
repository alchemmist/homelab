"""Exercise hard cutoff and pacing with independent simulated clocks."""

import io
from unittest.mock import patch

import pytest

from scripts.thanos_migration.cold_budget import Meter, Window
from scripts.thanos_migration.cold_tree import CHUNK


@pytest.mark.parametrize("bad", [0, -1, 100, 129701, True, 101.5])
def test_invalid_cutoff(bad: int) -> None:
    with patch("scripts.thanos_migration.cold_budget.time") as clock:
        clock.time.return_value = 100
        with pytest.raises(ValueError):
            Window(lambda: True, bad)


@pytest.mark.parametrize("reason", ["utc", "elapsed", "revoked"])
def test_stop_before_delayed_write(reason: str) -> None:
    output = io.BytesIO()
    allowed = True
    with patch("scripts.thanos_migration.cold_budget.time") as clock:
        clock.time.return_value = 100
        clock.monotonic.return_value = 10
        window = Window(lambda: allowed, 101)
        meter = Meter(output, window, 2)
        meter.write(b"a" * CHUNK)

        def expire(delay: float) -> None:
            nonlocal allowed
            assert delay == 0.5
            clock.time.return_value = 101 if reason == "utc" else 99
            clock.monotonic.return_value = 11 if reason == "elapsed" else 10.5
            allowed = reason != "revoked"

        clock.sleep.side_effect = expire
        with pytest.raises(ValueError):
            meter.write(b"b")
        allowed = True
        clock.time.return_value = 100
        clock.monotonic.return_value = 10
        assert not window() and output.tell() == CHUNK


@pytest.mark.parametrize("rate", [0, -1, 9, True, 1.5])
def test_unsupported_rate(rate: int) -> None:
    with patch("scripts.thanos_migration.cold_budget.time") as clock:
        clock.time.return_value = 100
        clock.monotonic.return_value = 10
        window = Window(lambda: True, 101)
        with pytest.raises(ValueError):
            Meter(io.BytesIO(), window, rate)
