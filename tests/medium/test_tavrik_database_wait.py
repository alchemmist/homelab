"""Offline readiness contracts for Tavrik's local database recreation."""

from __future__ import annotations

import subprocess
from http import HTTPStatus
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from tests.support.tavrik_runtime_smoke import Smoke

if TYPE_CHECKING:
    from pathlib import Path

    from tests.support.tavrik_contract import Node

RECOVERY_PROBE_COUNT = 3


def test_database_readiness_can_recover_after_http_probe_budget() -> None:
    smoke = Smoke.__new__(Smoke)
    smoke.docker = ["docker", "--host", "unix:///fixture.sock"]
    smoke.prefix = "tavrik-smoke-fixture"
    failed = subprocess.CompletedProcess([], 1, "", "")
    ready = subprocess.CompletedProcess([], 0, "", "")
    with (
        patch("subprocess.run", side_effect=[failed, failed, ready]) as run,
        patch("time.monotonic", side_effect=[0, 0, 61, 89]),
        patch("time.sleep"),
    ):
        smoke.wait_database_ready()
    assert run.call_count == RECOVERY_PROBE_COUNT
    assert all(
        call.args[0][-5:]
        == [
            "exec",
            "tavrik-smoke-fixture-database",
            "healthcheck.sh",
            "--connect",
            "--innodb_initialized",
        ]
        for call in run.call_args_list
    )


def test_database_readiness_failure_is_bounded_and_does_not_print_diagnostics(
    capsys: pytest.CaptureFixture[str],
) -> None:
    smoke = Smoke.__new__(Smoke)
    smoke.docker = ["docker", "--host", "unix:///fixture.sock"]
    smoke.prefix = "tavrik-smoke-fixture"
    with (
        patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "private")),
        patch("time.monotonic", side_effect=[0, 0, 91]),
        patch("time.sleep"),
        pytest.raises(AssertionError, match="Database did not initialize"),
    ):
        smoke.wait_database_ready()
    assert capsys.readouterr() == ("", "")


class ReadinessReachedError(Exception):
    """Stop an orchestration scenario after the readiness gate under test."""


def orchestration_smoke() -> Smoke:
    """Provide image and resource inputs without creating real Docker resources."""
    smoke = Smoke.__new__(Smoke)
    smoke.docker = ["docker", "--host", "unix:///fixture.sock"]
    smoke.prefix = "tavrik-smoke-fixture"
    smoke.database = {}
    smoke.web = {}
    smoke.migration_pod = {}
    smoke.created_volumes = []
    smoke.volumes = {}
    smoke.db_container = {"image": "fixture-db"}
    smoke.migration = {"image": "fixture-migration"}
    smoke.containers = {"frontend": {"image": "fixture-web"}}
    smoke.objects = []
    return smoke


def test_initial_migration_waits_for_database_readiness_gate() -> None:
    smoke = orchestration_smoke()
    events: list[str] = []

    def launch(name: str, *_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if name.endswith("-database"):
            events.append("database-started")
            return subprocess.CompletedProcess([], 0, "", "")
        assert events == ["database-started", "database-ready"]
        raise ReadinessReachedError

    with (
        patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")),
        patch.object(smoke, "launch", side_effect=launch),
        patch.object(smoke, "provision_fixture_users"),
        patch.object(smoke, "capture_database_address", create=True),
        patch.object(
            smoke,
            "wait_database_ready",
            create=True,
            side_effect=lambda: events.append("database-ready"),
        ),
        pytest.raises(ReadinessReachedError),
    ):
        smoke.prepare()


def test_recreated_database_waits_before_http_readiness() -> None:
    smoke = orchestration_smoke()
    events: list[str] = []

    def launch(name: str, *_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if name.endswith("-database"):
            events.append("database-started")
            return subprocess.CompletedProcess([], 0, "", "")
        return subprocess.CompletedProcess([], 1, "", "")

    def wait_status(_origin: str, status: int) -> None:
        if events and status == HTTPStatus.OK:
            assert events == ["database-started", "database-ready"]
            raise ReadinessReachedError

    responses = [(200, {"X-Frame-Options": "DENY"}, b"asset")] * 5 + [
        (
            200,
            {
                "X-Frame-Options": "SAMEORIGIN",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            },
            b"svg",
        ),
        (401, {}, b""),
    ]
    with (
        patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")),
        patch.object(smoke, "prepare"),
        patch.object(smoke, "start_web", return_value="http://127.0.0.1:8080"),
        patch.object(smoke, "verify_liveness"),
        patch.object(smoke, "verify_database_access"),
        patch.object(smoke, "response", side_effect=responses),
        patch.object(smoke, "launch", side_effect=launch),
        patch.object(smoke, "provision_fixture_users"),
        patch.object(smoke, "capture_database_address", create=True),
        patch.object(smoke, "wait_status", side_effect=wait_status),
        patch.object(
            smoke,
            "wait_database_ready",
            create=True,
            side_effect=lambda: events.append("database-ready"),
        ),
        pytest.raises(ReadinessReachedError),
    ):
        smoke.run()


@pytest.mark.parametrize("name", ["backend", "migrate"])
def test_client_database_name_survives_fixture_server_stop(name: str, tmp_path: Path) -> None:
    from tests.support.tavrik_mariadb_fixture import HOST, WRONG_HOST

    smoke = orchestration_smoke()
    smoke.private = tmp_path
    smoke.created_containers = []
    smoke.database_address = "172.30.0.2"
    pod: Node = {"securityContext": {"runAsUser": 10001}, "volumes": []}
    container: Node = {"name": name, "image": "fixture", "env": [], "volumeMounts": []}
    with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
        smoke.launch("fixture-client", pod, container)
    argv = run.call_args.args[0]
    mappings = [argv[index + 1] for index, value in enumerate(argv) if value == "--add-host"]
    assert mappings == [HOST + ":172.30.0.2", WRONG_HOST + ":172.30.0.2"]


def test_recreated_fixture_database_reuses_its_private_address(tmp_path: Path) -> None:
    smoke = orchestration_smoke()
    smoke.private = tmp_path
    smoke.created_containers = []
    smoke.database_address = "172.30.0.2"
    smoke.db_container = {"name": "database", "image": "fixture", "env": [], "volumeMounts": []}
    pod: Node = {"securityContext": {"runAsUser": 999}, "volumes": []}
    with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
        smoke.launch("fixture-database", pod, smoke.db_container)
    argv = run.call_args.args[0]
    assert argv[argv.index("--ip") + 1] == "172.30.0.2"
