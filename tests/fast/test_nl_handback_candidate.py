"""Never rebind a coordinated handback to a replacement during exec startup."""

import runpy
from pathlib import Path

import pytest

bind = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "tools/rehearsals/nl-coordinated-handback.py")
)["bind_candidate"]
OLD = ("uid", "a" * 64, 42, "100")


def test_same_process_may_exec() -> None:
    assert bind("uid", None, OLD) == bind("uid", OLD, OLD) == OLD


@pytest.mark.parametrize(
    "row",
    [
        ("other", *OLD[1:]),
        ("uid", "b" * 64, *OLD[2:]),
        (*OLD[:2], 43, "100"),
        (*OLD[:3], "101"),
        ("uid", "", 0, "0"),
    ],
)
def test_changed_candidate_is_not_a_retry(row: tuple[str, str, int, str]) -> None:
    with pytest.raises(RuntimeError, match="Unexpected or replaced handback candidate"):
        bind("uid", OLD, row)


@pytest.mark.parametrize(
    "identity",
    [
        ("other", "a" * 64, 42, "100"),
        ("uid", "a" * 63, 42, "100"),
        ("uid", "g" * 64, 42, "100"),
        ("uid", "a" * 64, 1, "100"),
        ("uid", "a" * 64, 42, ""),
        ("uid", "a" * 64, 42, "0"),
    ],
)
def test_first_observation_must_identify_a_process(identity: tuple[str, str, int, str]) -> None:
    with pytest.raises(RuntimeError, match="Unexpected or replaced handback candidate"):
        bind("uid", None, identity)
