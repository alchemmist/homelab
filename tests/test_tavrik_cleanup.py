"""Offline failure contracts for disposable Tavrik smoke resources."""

import subprocess
from unittest.mock import patch

import pytest

from tests.tavrik_runtime_smoke import Smoke


def smoke_resources() -> Smoke:
    """Provide already-created resource ownership without contacting Docker."""
    smoke = Smoke.__new__(Smoke)
    smoke.docker = ["docker", "--host", "unix:///fixture.sock"]
    smoke.prefix = "tavrik-smoke-fixture"
    smoke.created_containers = ["fixture-first", "fixture-last", "fixture-last"]
    smoke.created_volumes = ["fixture-data", "fixture-photos"]
    smoke.network_created = True
    return smoke


@pytest.mark.parametrize("failed_index", [0, 2, 4])
@pytest.mark.parametrize("failure_type", [subprocess.TimeoutExpired, OSError])
def test_removal_exception_does_not_skip_other_owned_resources(
    failed_index: int, failure_type: type[Exception], capsys: pytest.CaptureFixture[str]
) -> None:
    smoke = smoke_resources()
    attempted: list[str] = []
    expected = ["fixture-last", "fixture-first", "fixture-data", "fixture-photos", smoke.prefix]

    def remove(arguments: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        attempted.append(arguments[-1])
        if arguments[-1] == expected[failed_index]:
            if failure_type is subprocess.TimeoutExpired:
                raise subprocess.TimeoutExpired(arguments, 180, stderr="private diagnostic")
            message = "private diagnostic"
            raise OSError(message)
        return subprocess.CompletedProcess(arguments, 0, "", "")

    with patch("subprocess.run", side_effect=remove):
        smoke.cleanup()
    assert attempted == expected
    output = capsys.readouterr()
    assert expected[failed_index] in output.err
    assert failure_type.__name__ in output.err
    assert "private diagnostic" not in output.err
    assert not output.out


def test_successful_cleanup_is_silent_and_does_not_remove_uncreated_network(
    capsys: pytest.CaptureFixture[str],
) -> None:
    smoke = smoke_resources()
    smoke.network_created = False
    with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
        smoke.cleanup()
    assert [call.args[0][-1] for call in run.call_args_list] == [
        "fixture-last",
        "fixture-first",
        "fixture-data",
        "fixture-photos",
    ]
    assert capsys.readouterr() == ("", "")


def test_all_failed_removals_are_reported_without_masking_original_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    smoke = smoke_resources()
    original = ValueError("original smoke failure")

    def fail_with_cleanup() -> None:
        try:
            raise original
        finally:
            smoke.cleanup()

    with (
        patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "private")),
        pytest.raises(ValueError, match="original smoke failure") as failure,
    ):
        fail_with_cleanup()
    assert failure.value is original
    output = capsys.readouterr()
    for name in ["fixture-first", "fixture-last", "fixture-data", "fixture-photos", smoke.prefix]:
        assert name in output.err
    assert "private" not in output.err
