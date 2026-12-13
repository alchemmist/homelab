"""Simulate a full independent recovery window without cluster access."""

import math

import pytest

from scripts.thanos_migration.observer import (
    MAX_GAP_SECONDS,
    RECOVERY_SECONDS,
    REQUIRED,
    Observation,
    RecoveryWindow,
)


def observations(now: float) -> dict[str, Observation]:
    return dict.fromkeys(REQUIRED, Observation(True, now))


def recovered() -> RecoveryWindow:
    window = RecoveryWindow()
    for tick in range(0, RECOVERY_SECONDS, 5):
        assert not window.evaluate(observations(tick), now=tick, monotonic=tick)
    assert window.evaluate(
        observations(RECOVERY_SECONDS), now=RECOVERY_SECONDS, monotonic=RECOVERY_SECONDS
    )
    return window


@pytest.mark.parametrize("name", sorted(REQUIRED))
def test_any_veto_requires_full_recovery(name: str) -> None:
    window = recovered()
    now = RECOVERY_SECONDS + 1
    signals = observations(now)
    signals[name] = Observation(False, now)
    assert not window.evaluate(signals, now=now, monotonic=now)
    assert not window.evaluate(observations(now + 1), now=now + 1, monotonic=now + 1)


@pytest.mark.parametrize("age", [-1, MAX_GAP_SECONDS + 1, math.nan, math.inf])
def test_expired_evidence_is_not_a_healthy_sample(age: float) -> None:
    window = recovered()
    now = RECOVERY_SECONDS + 1
    signals = observations(now)
    signals["disk_budget"] = Observation(True, now - age)
    assert not window.evaluate(signals, now=now, monotonic=now)
    assert not window.evaluate(observations(now + 1), now=now + 1, monotonic=now + 1)


@pytest.mark.parametrize("delta", [0, -1, MAX_GAP_SECONDS + 1, math.inf, math.nan])
def test_clock_discontinuity_resets_window(delta: float) -> None:
    now = RECOVERY_SECONDS + 1
    changed = RECOVERY_SECONDS + delta
    assert not recovered().evaluate(observations(now), now=now, monotonic=changed)
    assert not recovered().evaluate(observations(changed), now=changed, monotonic=now)


def test_incomplete_or_unexpected_signal_sets_fail_closed() -> None:
    now = RECOVERY_SECONDS + 1
    signals = observations(now)
    del signals["auth"]
    assert not recovered().evaluate(signals, now=now, monotonic=now)
    assert not recovered().evaluate(
        observations(now) | {"unknown": Observation(True, now)}, now=now, monotonic=now
    )


def test_faster_clock_cannot_shorten_recovery() -> None:
    window = RecoveryWindow()
    for tick in range(0, RECOVERY_SECONDS + 1, 5):
        now = tick * 0.9
        assert not window.evaluate(observations(now), now=now, monotonic=tick)


def test_missing_signal_resets_history_even_after_recovery() -> None:
    window = recovered()
    now = RECOVERY_SECONDS + 1
    assert not window.evaluate({}, now=now, monotonic=now)
    assert not window.evaluate(observations(now + 1), now=now + 1, monotonic=now + 1)
    assert not RecoveryWindow().evaluate(observations(now), now=now, monotonic=now)
