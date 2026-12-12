"""Offline failure contracts for disposable Tavrik smoke resources."""

import json
import subprocess
from contextlib import ExitStack
from unittest.mock import patch

import pytest

from tests.support.tavrik_runtime_smoke import Smoke, main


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


@pytest.mark.parametrize("failed_index", [0, 2, 4])
@pytest.mark.parametrize("failure_mode", ["exit", "timeout", "oserror"])
def test_main_fails_when_successful_checks_cannot_clean_up(
    failed_index: int, failure_mode: str, capsys: pytest.CaptureFixture[str]
) -> None:
    smoke = smoke_resources()
    expected = [
        "fixture-last",
        "fixture-first",
        "fixture-data",
        "fixture-photos",
        smoke.prefix,
    ]
    attempted: list[str] = []

    def remove(arguments: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        attempted.append(arguments[-1])
        if arguments[-1] == expected[failed_index]:
            if failure_mode == "timeout":
                raise subprocess.TimeoutExpired(arguments, 180, stderr="private diagnostic")
            if failure_mode == "oserror":
                message = "private diagnostic"
                raise OSError(message)
            return subprocess.CompletedProcess(arguments, 1, "", "private diagnostic")
        return subprocess.CompletedProcess(arguments, 0, "", "")

    with (
        patch("tests.support.tavrik_runtime_smoke.Smoke", return_value=smoke),
        patch.object(smoke, "run", return_value={"result": "passed", "checks": ["fixture"]}),
        patch("sys.argv", ["smoke", "--docker-config", "/unused"]),
        patch("subprocess.run", side_effect=remove),
        pytest.raises(RuntimeError, match="cleanup"),
    ):
        main()
    assert attempted == expected
    output = capsys.readouterr()
    assert not output.out
    assert expected[failed_index] in output.err
    assert "private diagnostic" not in output.err


def test_main_reports_success_only_after_cleanup(
    capsys: pytest.CaptureFixture[str],
) -> None:
    smoke = smoke_resources()
    expected = [
        "fixture-last",
        "fixture-first",
        "fixture-data",
        "fixture-photos",
        smoke.prefix,
    ]
    attempted: list[str] = []
    report = {"result": "passed", "checks": ["fixture"]}

    def remove(arguments: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        assert not capsys.readouterr().out
        attempted.append(arguments[-1])
        return subprocess.CompletedProcess(arguments, 0, "", "")

    with (
        patch("tests.support.tavrik_runtime_smoke.Smoke", return_value=smoke),
        patch.object(smoke, "run", return_value=report),
        patch("sys.argv", ["smoke", "--docker-config", "/unused"]),
        patch("subprocess.run", side_effect=remove),
    ):
        main()
    assert attempted == expected
    output = capsys.readouterr()
    assert json.loads(output.out) == report
    assert not output.err


def test_main_preserves_check_failure_when_cleanup_also_fails(
    capsys: pytest.CaptureFixture[str],
) -> None:
    smoke = smoke_resources()
    original = ValueError("original smoke failure")
    with (
        patch("tests.support.tavrik_runtime_smoke.Smoke", return_value=smoke),
        patch.object(smoke, "run", side_effect=original),
        patch("sys.argv", ["smoke", "--docker-config", "/unused"]),
        patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess([], 1, "", "private"),
        ),
        pytest.raises(ValueError, match="original smoke failure") as failure,
    ):
        main()
    assert failure.value is original
    output = capsys.readouterr()
    assert not output.out
    assert "cleanup_failures" in output.err
    assert "private" not in output.err


def test_runtime_checks_return_report_without_publishing_success(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Keep the real check runner; substitute its Docker and HTTP boundaries."""
    smoke = smoke_resources()
    smoke.migration_pod = {}
    smoke.migration = {}
    smoke.database = {}
    smoke.db_container = {}

    def response(_origin: str, path: str) -> tuple[int, dict[str, str], bytes]:
        if path == "/api/orders":
            return 401, {}, b""
        headers = {"X-Frame-Options": "DENY"}
        if path.endswith(".svg"):
            headers = {
                "X-Frame-Options": "SAMEORIGIN",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            }
        return 200, headers, b"fixture"

    with ExitStack() as stack:
        for method in [
            "prepare",
            "wait_status",
            "verify_liveness",
            "verify_database_access",
            "wait_database_ready",
            "remove_web",
        ]:
            stack.enter_context(patch.object(smoke, method))
        stack.enter_context(patch.object(smoke, "start_web", return_value="http://fixture"))
        stack.enter_context(patch.object(smoke, "response", side_effect=response))
        stack.enter_context(
            patch.object(
                smoke,
                "launch",
                side_effect=[
                    subprocess.CompletedProcess([], 1, "", ""),
                    subprocess.CompletedProcess([], 0, "", ""),
                ],
            )
        )
        stack.enter_context(
            patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess([], 0, "retained", ""),
            )
        )
        report = smoke.run()
    assert not capsys.readouterr().out
    assert report["result"] == "passed"
    assert "recreation-persistence" in report["checks"]
