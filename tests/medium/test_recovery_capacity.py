"""Guard recovery sizing assumptions separately from restore acceptance."""

from dataclasses import replace

import pytest

from scripts.recovery_capacity import Scenario

PLAN = Scenario(1000, 7, 3, 200, 50)


def test_unknown_archive_is_not_free() -> None:
    assert PLAN.estimate() == {
        "base_slots": 5,
        "base_storage_bytes": 5000,
        "base_only_restore_bps": 54,
        "combined_storage_bytes": None,
        "latest_restore_bps": None,
        "average_upload_bps": None,
    }


def test_include_predecessor_log_tail_and_round_up() -> None:
    assert replace(PLAN, daily_log_bytes=101).estimate() == {
        "base_slots": 5,
        "base_storage_bytes": 5000,
        "base_only_restore_bps": 54,
        "combined_storage_bytes": 6010,
        "latest_restore_bps": 70,
        "average_upload_bps": 1,
    }


def test_exact_boundary_and_staging() -> None:
    result = Scenario(3569828129, 7, 1, 3600, 1800).estimate()
    assert result["base_slots"] == 9
    assert result["base_storage_bytes"] == 32128453161


@pytest.mark.parametrize(
    "bad",
    [
        replace(PLAN, base_bytes=0),
        replace(PLAN, retention_days=-1),
        replace(PLAN, base_interval_days=0),
        replace(PLAN, nontransfer_seconds=-1),
        replace(PLAN, nontransfer_seconds=200),
        replace(PLAN, daily_log_bytes=0),
        replace(PLAN, daily_log_bytes=-1),
    ],
)
def test_reject_invalid_envelopes(bad: Scenario) -> None:
    with pytest.raises(ValueError):
        bad.estimate()


def test_retention_shorter_than_base_interval() -> None:
    result = Scenario(1000, 1, 7, 200, 50, daily_log_bytes=100).estimate()
    assert result["base_slots"] == 3
    assert result["combined_storage_bytes"] == 3800
    assert result["latest_restore_bps"] == 91
