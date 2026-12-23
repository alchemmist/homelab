"""Tests for the vpn_failover role's embedded failover script.

WARM_RETURN_WINDOW_SECONDS and the sibling named constants are
named mirrors of the watchdog defaults asserted below.
"""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar, Protocol, TypedDict, cast, override
from unittest import mock

import pytest

SOURCE = Path(__file__).resolve().parents[3] / "ansible/roles/vpn_failover/files/vpn_failover.py"

WARM_RETURN_WINDOW_SECONDS = 1800
WEBSOCKET_FORBIDDEN_STATUS = 403
KUBERNETES_START_TIMEOUT_SECONDS = 180
UNIT_COMMAND_TIMEOUT_SECONDS = 40
CONFIGURED_K3S_START_TIMEOUT_SECONDS = 240
EXPECTED_UNHEALTHY_HEALTH_CALLS = 7
STATE_FILE_MODE = 0o600
SPEC = importlib.util.spec_from_file_location("vpn_failover", SOURCE)
if SPEC is None or SPEC.loader is None:
    reason = "Cannot load the deployed failover watchdog"
    raise RuntimeError(reason)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def field_map(value: object, key: str) -> dict[str, object]:
    """Return one decoded yaml mapping field of its parent document."""
    return cast("dict[str, object]", cast("dict[str, object]", value)[key])


def field_rows(value: object, key: str) -> list[dict[str, object]]:
    """Return one decoded yaml list field of its parent document."""
    return cast("list[dict[str, object]]", cast("dict[str, object]", value)[key])


def find_named(rows: object, name: str) -> dict[str, object]:
    """Return the first row whose name field matches the given value."""
    return next(r for r in cast("list[dict[str, object]]", rows) if r["name"] == name)


class _ProbeDiagnostics(TypedDict, total=False):
    """Shape of the diagnostics the probe watchdog must expose."""

    stage: str
    exception: str
    http_status: int


class _ProbeHealth(TypedDict):
    """Shape of one health() result from the probe watchdog."""

    healthy: bool
    errors: list[str]
    websocket_diagnostics: _ProbeDiagnostics


class _ProbeWatchdog(Protocol):
    """Methods of the dynamic probe watchdog used by the diagnostics tests."""

    def health(self) -> _ProbeHealth:
        """Return one classified health result."""
        ...


class _FakeBody(Protocol):
    """Attribute contract shared by the typed FakeWatchdog override functions."""

    state: Path
    agent: str
    good: bool
    uptime: float
    events: list[object]
    running: set[str]
    stuck: bool
    ports: list[object]
    invalid: bool


def _fake_init(self: _FakeBody, directory: str) -> None:
    MODULE.Watchdog.__init__(
        self,
        {
            "state_dir": directory,
            "listen_ports": [],
            "failure_threshold": 4,
            "confirmation_interval_seconds": 0,
            "native_start_grace_seconds": 0,
        },
    )
    self.good = False
    self.uptime = 300
    self.events = []
    self.running = set()
    self.stuck = False
    self.ports = []
    self.invalid = False


def _fake_processes(_self: _FakeBody) -> list[object]:
    return []


def _fake_service_installed(self: _FakeBody, unit: str) -> bool:
    return unit == self.agent


def _fake_clock(self: _FakeBody) -> tuple[str, float]:
    return "boot-one", self.uptime


def _fake_health(self: _FakeBody) -> dict[str, object]:
    return {
        "healthy": self.good,
        "errors": []
        if self.good
        else [
            "TCP listener unavailable: 32087",
            "Public VPN TLS/WebSocket handshake failed",
        ],
    }


def _fake_preflight(self: _FakeBody) -> None:
    if self.invalid:
        msg = "Missing assets"
        raise RuntimeError(msg)


def _fake_fence(self: _FakeBody) -> None:
    self.events.append("fence")
    if self.stuck:
        msg = "Cannot fence"
        raise RuntimeError(msg)


def _fake_guard(self: _FakeBody) -> None:
    if not (self.state / "active").exists() or self.stuck:
        msg = "Unsafe start"
        raise RuntimeError(msg)


def _fake_occupied(self: _FakeBody) -> list[object]:
    return self.ports


def _fake_service_active(self: _FakeBody, unit: str) -> bool:
    return unit in self.running


def _fake_command(self: _FakeBody, *args: str) -> str:
    self.events.append(args)
    if args[1] == "start":
        self.running.add(args[2])
    elif args[1] == "stop":
        self.running.discard(args[2])
    return ""


_FAKE_METHODS: dict[str, object] = {
    "__init__": _fake_init,
    "processes": _fake_processes,
    "service_installed": _fake_service_installed,
    "clock": _fake_clock,
    "health": _fake_health,
    "preflight": _fake_preflight,
    "fence": _fake_fence,
    "guard": _fake_guard,
    "occupied": _fake_occupied,
    "service_active": _fake_service_active,
    "command": _fake_command,
}

FakeWatchdog = type("FakeWatchdog", (MODULE.Watchdog,), _FAKE_METHODS)


class FailoverTests(unittest.TestCase):
    """Tests for FailoverTests."""

    @override
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.watchdog = FakeWatchdog(self.directory.name)

    def test_boot_grace_avoids_failure_counting(self) -> None:
        self.watchdog.uptime = 20
        assert self.watchdog.tick() == {"mode": "grace"}
        assert not (self.watchdog.state / "failures.json").exists()

    def test_four_failures_required_and_latch_persisted(self) -> None:
        for count in range(1, 4):
            assert self.watchdog.tick()["failures"] == count
            assert not self.watchdog.running
        assert self.watchdog.tick()["mode"] == "fallback"
        assert (self.watchdog.state / "active").exists()
        assert self.watchdog.events[0] == "fence"
        assert self.watchdog.running == set(MODULE.NATIVE_UNITS)

    def test_recovery_resets_consecutive_errors(self) -> None:
        self.watchdog.tick()
        self.watchdog.good = True
        assert self.watchdog.tick()["failures"] == 0
        self.watchdog.good = False
        assert self.watchdog.tick()["failures"] == 1

    def test_failed_fencing_preserves_latch_without_native_start(self) -> None:
        self.watchdog.stuck = True
        with pytest.raises(RuntimeError):
            self.watchdog.activate()
        assert (self.watchdog.state / "active").exists()
        assert not self.watchdog.running
        self.watchdog.stuck = False
        self.watchdog.tick()
        assert self.watchdog.running == set(MODULE.NATIVE_UNITS)

    def test_missing_assets_do_not_fence_working_kubernetes(self) -> None:
        self.watchdog.invalid = True
        with pytest.raises(RuntimeError):
            self.watchdog.activate()
        assert not (self.watchdog.state / "active").exists()
        assert self.watchdog.events == []

    def test_occupied_ports_prevent_first_native_start(self) -> None:
        self.watchdog.ports = [("tcp", 443)]
        with pytest.raises(RuntimeError):
            self.watchdog.activate()
        assert not self.watchdog.running
        assert (self.watchdog.state / "active").exists()

    def test_healthy_fallback_does_not_automatically_fail_back(self) -> None:
        self.watchdog.activate()
        self.watchdog.good = True
        self.watchdog.tick()
        assert (self.watchdog.state / "active").exists()
        assert self.watchdog.agent not in self.watchdog.running

    def test_maintenance_inhibit_prevents_actions(self) -> None:
        (self.watchdog.state / "inhibit").touch()
        assert self.watchdog.tick() == {"mode": "inhibited"}
        assert self.watchdog.events == []

    def test_failback_keeps_fence_when_native_ports_remain(self) -> None:
        self.watchdog.activate()
        self.watchdog.ports = [("tcp", 443)]
        with pytest.raises(RuntimeError):
            self.watchdog.failback()
        assert (self.watchdog.state / "active").exists()
        assert self.watchdog.agent not in self.watchdog.running

    def test_failback_releases_latch_after_stopping_native_and_adds_grace(self) -> None:
        self.watchdog.activate()
        self.watchdog.failback()
        assert not (self.watchdog.state / "active").exists()
        assert self.watchdog.running == {self.watchdog.agent}
        assert self.watchdog.tick() == {"mode": "grace"}

    def test_new_boot_resets_old_failures(self) -> None:
        self.watchdog.write(
            "failures.json", {"boot_id": "old", "failures": 100, "grace_until": 999999}
        )
        assert self.watchdog.tick()["failures"] == 1

    def test_partial_activation_does_not_restart_running_units(self) -> None:
        self.watchdog.activate()
        self.watchdog.running.remove(MODULE.NATIVE_UNITS[-1])
        self.watchdog.events.clear()
        self.watchdog.tick()
        assert self.watchdog.events == [
            "fence",
            ("systemctl", "start", MODULE.NATIVE_UNITS[-1]),
        ]

    def test_partial_activation_refuses_inactive_unit_port_conflict(self) -> None:
        self.watchdog.activate()
        unit = MODULE.NATIVE_UNITS[-1]
        self.watchdog.running.remove(unit)
        self.watchdog.config["native_unit_ports"] = {unit: [{"protocol": "tcp", "port": 443}]}
        self.watchdog.ports = [("tcp", 443)]
        with pytest.raises(RuntimeError):
            self.watchdog.tick()
        assert unit not in self.watchdog.running

    def test_unhealthy_active_native_services_restart_after_threshold(self) -> None:
        self.watchdog.activate()
        self.watchdog.events.clear()
        self.watchdog.tick()
        self.watchdog.tick()
        assert not any(
            isinstance(event, tuple) and event[1] == "stop" for event in self.watchdog.events
        )
        assert self.watchdog.tick()["restarted"]
        assert self.watchdog.running == set(MODULE.NATIVE_UNITS)
        assert (self.watchdog.state / "active").exists()

    def test_native_recovery_health_resets_restart_counter(self) -> None:
        self.watchdog.activate()
        self.watchdog.tick()
        self.watchdog.good = True
        assert self.watchdog.tick()["failures"] == 0
        self.watchdog.good = False
        assert self.watchdog.tick()["failures"] == 1

    def test_pidfd_signal_targets_verified_kubernetes_process(self) -> None:
        with (
            mock.patch.object(MODULE.os, "pidfd_open", return_value=91, create=True),
            mock.patch.object(MODULE.signal, "pidfd_send_signal", create=True) as send,
            mock.patch.object(MODULE.os, "close") as close,
            mock.patch.object(MODULE.Path, "read_text", return_value="0::/kubepods/pod-one"),
        ):
            self.watchdog.terminate(123, MODULE.signal.SIGTERM)
        send.assert_called_once_with(91, MODULE.signal.SIGTERM)
        close.assert_called_once_with(91)

    def test_changed_process_cgroup_refuses_signal(self) -> None:
        with (
            mock.patch.object(MODULE.os, "pidfd_open", return_value=91, create=True),
            mock.patch.object(MODULE.signal, "pidfd_send_signal", create=True) as send,
            mock.patch.object(MODULE.os, "close"),
            mock.patch.object(
                MODULE.Path, "read_text", return_value="0::/system.slice/ssh.service"
            ),
            pytest.raises(RuntimeError),
        ):
            self.watchdog.terminate(123, MODULE.signal.SIGTERM)
        send.assert_not_called()


class KubernetesFencingTests(unittest.TestCase):
    """Tests for KubernetesFencingTests."""

    @override
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.watchdog = MODULE.Watchdog(
            {"state_dir": self.directory.name, "agent_unit": "k3s.service"}
        )
        self.loads = {"k3s-agent.service": "loaded", "k3s.service": "loaded"}
        self.active = {"k3s-agent.service", "k3s.service"}
        self.commands: list[tuple[str, ...]] = []
        self.watchdog.command = self.command

    def command(self, *args: str) -> str | None:
        self.commands.append(args)
        if args[1] == "show":
            if args[3] == "--property=LoadState":
                return self.loads[args[2]]
            return "active" if args[2] in self.active else "inactive"
        if args[1] == "stop":
            self.active.discard(args[2])
        return None

    def test_fence_stops_both_installed_units(self) -> None:
        with mock.patch.object(self.watchdog, "processes", return_value=[]):
            self.watchdog.fence()
        assert not self.active
        assert ("systemctl", "stop", "k3s-agent.service") in self.commands
        assert ("systemctl", "stop", "k3s.service") in self.commands

    def test_missing_agent_is_ignored_but_server_is_stopped(self) -> None:
        self.loads["k3s-agent.service"] = "not-found"
        self.active = {"k3s.service"}
        with mock.patch.object(self.watchdog, "processes", return_value=[]):
            self.watchdog.fence()
        assert ("systemctl", "stop", "k3s-agent.service") not in self.commands
        assert not self.active

    def test_active_server_blocks_native_even_when_agent_is_absent(self) -> None:
        (self.watchdog.state / "active").touch()
        self.loads["k3s-agent.service"] = "not-found"
        self.active = {"k3s.service"}
        with (
            mock.patch.object(self.watchdog, "processes", return_value=[]),
            pytest.raises(RuntimeError, match="verified Kubernetes fencing"),
        ):
            self.watchdog.guard()

    def test_unknown_load_state_fails_closed(self) -> None:
        self.loads["k3s.service"] = "error"
        with pytest.raises(RuntimeError, match="Cannot verify systemd unit"):
            self.watchdog.fence()
        assert not any(args[1] == "stop" for args in self.commands)

    def test_fence_refuses_service_still_active(self) -> None:
        with (
            mock.patch.object(self.watchdog, "service_active", return_value=True),
            mock.patch.object(self.watchdog, "processes") as processes,
            pytest.raises(RuntimeError, match="did not stop"),
        ):
            self.watchdog.fence()
        processes.assert_not_called()

    def test_server_and_agent_cgroups_are_both_fenced(self) -> None:
        for unit in self.watchdog.fenced_units:
            with (
                self.subTest(unit=unit),
                mock.patch.object(MODULE.os, "pidfd_open", return_value=91, create=True),
                mock.patch.object(MODULE.signal, "pidfd_send_signal", create=True) as send,
                mock.patch.object(MODULE.os, "close"),
                mock.patch.object(
                    MODULE.Path, "read_text", return_value="0::/system.slice/" + unit
                ),
            ):
                self.watchdog.terminate(123, MODULE.signal.SIGTERM)
                send.assert_called_once_with(91, MODULE.signal.SIGTERM)

    def test_failback_starts_only_configured_server(self) -> None:
        (self.watchdog.state / "active").touch()
        with (
            mock.patch.object(self.watchdog, "processes", return_value=[]),
            mock.patch.object(self.watchdog, "occupied", return_value=[]),
            mock.patch.object(self.watchdog, "clock", return_value=("boot", 300)),
        ):
            self.watchdog.failback()
        assert [args for args in self.commands if args[1] == "start"] == [
            ("systemctl", "start", "k3s.service")
        ]
        assert not (self.watchdog.state / "active").exists()


class ProbeDiagnosticsTests(unittest.TestCase):
    """Tests for ProbeDiagnosticsTests."""

    def probe_instance(self) -> _ProbeWatchdog:
        """Build one probe watchdog of the dynamic module as a typed local value."""
        instance: _ProbeWatchdog = MODULE.Watchdog(
            {
                "tcp_endpoints": [],
                "websocket": {"host": "example.invalid", "path": "/private-route"},
            }
        )
        return instance

    def test_connect_failure_is_classified_without_exception_text(self) -> None:
        with mock.patch.object(
            MODULE.socket,
            "create_connection",
            side_effect=TimeoutError("sensitive diagnostic text"),
        ):
            result = self.probe_instance().health()
        assert not result["healthy"]
        assert result["websocket_diagnostics"]["stage"] == "tcp_connect"
        assert result["websocket_diagnostics"]["exception"] == "TimeoutError"
        assert "sensitive" not in json.dumps(result)
        assert "private-route" not in json.dumps(result)

    def test_rejected_upgrade_records_only_numeric_status(self) -> None:
        context = mock.MagicMock()
        stream = context.wrap_socket.return_value.__enter__.return_value
        stream.recv.return_value = b"HTTP/1.1 403 Forbidden\r\n\r\nprivate data"
        with (
            mock.patch.object(MODULE.ssl, "create_default_context", return_value=context),
            mock.patch.object(MODULE.socket, "create_connection"),
        ):
            result = self.probe_instance().health()
        assert result["websocket_diagnostics"]["http_status"] == WEBSOCKET_FORBIDDEN_STATUS
        assert result["websocket_diagnostics"]["stage"] == "websocket_response"
        assert "private data" not in json.dumps(result)


class CommandDeadlineTests(unittest.TestCase):
    """Tests for CommandDeadlineTests."""

    def test_rejoining_kubernetes_has_separate_deadline(self) -> None:
        w = MODULE.Watchdog({})
        with mock.patch.object(MODULE.subprocess, "run") as run:
            run.return_value.stdout = ""
            w.command("systemctl", "start", "k3s.service")
            assert run.call_args.kwargs["timeout"] == KUBERNETES_START_TIMEOUT_SECONDS
            w.command("systemctl", "stop", "k3s.service")
            assert run.call_args.kwargs["timeout"] == UNIT_COMMAND_TIMEOUT_SECONDS
            w.command("systemctl", "start", "homelab-vpn-primary.service")
            assert run.call_args.kwargs["timeout"] == UNIT_COMMAND_TIMEOUT_SECONDS

    def test_kubernetes_deadline_can_be_configured(self) -> None:
        w = MODULE.Watchdog({"kubernetes_start_timeout_seconds": 240})
        with mock.patch.object(MODULE.subprocess, "run") as run:
            run.return_value.stdout = ""
            w.command("systemctl", "start", "k3s-agent.service")
            assert run.call_args.kwargs["timeout"] == CONFIGURED_K3S_START_TIMEOUT_SECONDS


class HardeningTests(unittest.TestCase):
    """Tests for HardeningTests."""

    @override
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.w = FakeWatchdog(self.directory.name)

    def test_tls_timeout_only_stays_unhealthy_without_fencing(self) -> None:
        timeout = {
            "healthy": False,
            "errors": ["Public VPN TLS/WebSocket handshake failed"],
            "websocket_diagnostics": {
                "stage": "tls_handshake",
                "exception": "TimeoutError",
            },
        }
        self.w.health = mock.Mock(return_value=timeout)
        for _ in range(8):
            result = self.w.tick()
            assert not result["healthy"]
            assert result["failures"] == 0
        self.w.health.side_effect = [
            {
                "healthy": False,
                "errors": [
                    "TCP listener unavailable: 32087",
                    "Public VPN TLS/WebSocket handshake failed",
                ],
            }
        ] * 4 + [timeout]
        result = self.w.tick()
        for _ in range(3):
            result = self.w.tick()
        assert result["activation_cancelled"]
        assert not self.w.events

    def test_live_k3s_is_allowed_to_repair_dead_workload(self) -> None:
        self.w.running.add(self.w.agent)
        for _ in range(8):
            assert self.w.tick()["failures"] == 0
        assert not self.w.events

    def test_return_window_survives_restart(self) -> None:
        self.w.activate()
        assert self.w.return_window() == WARM_RETURN_WINDOW_SECONDS
        other = FakeWatchdog(self.directory.name)
        other.uptime += 1799
        assert other.return_window() == 1
        other.uptime += 2
        assert other.return_window() == 0

    def test_recovery_during_confirmation_cancels_fencing(self) -> None:
        self.w.health = mock.Mock(
            side_effect=[
                {
                    "healthy": False,
                    "errors": [
                        "TCP listener unavailable: 32087",
                        "Public VPN TLS/WebSocket handshake failed",
                    ],
                }
            ]
            * 4
            + [{"healthy": True, "errors": []}]
        )
        for _ in range(3):
            self.w.tick()
        result = self.w.tick()
        assert result["activation_cancelled"]
        assert result["failures"] == 0
        assert self.w.events == []
        assert not (self.w.state / "active").exists()

    def test_all_confirmation_samples_must_remain_unhealthy(self) -> None:
        """Require four health calls plus two confirmations plus native."""
        self.w.health = mock.Mock(
            return_value={
                "healthy": False,
                "errors": [
                    "TCP listener unavailable: 32087",
                    "Public VPN TLS/WebSocket handshake failed",
                ],
            }
        )
        result = self.w.tick()
        for _ in range(3):
            result = self.w.tick()
        assert result["mode"] == "fallback"
        assert self.w.health.call_count == EXPECTED_UNHEALTHY_HEALTH_CALLS
        assert self.w.events[0] == "fence"

    def test_native_warmup_does_not_count_startup_failures(self) -> None:
        self.w.config["native_start_grace_seconds"] = 30
        assert self.w.activate()["warming_up"]
        for _ in range(5):
            assert self.w.tick()["warming_up"]
        assert not any(isinstance(e, tuple) and e[1] == "stop" for e in self.w.events)
        self.w.uptime += 31
        assert self.w.tick()["failures"] == 1

    def test_native_restart_cancelled_if_confirmation_recovers(self) -> None:
        self.w.activate()
        self.w.tick()
        self.w.tick()
        self.w.health = mock.Mock(
            side_effect=[
                {
                    "healthy": False,
                    "errors": [
                        "TCP listener unavailable: 32087",
                        "Public VPN TLS/WebSocket handshake failed",
                    ],
                },
                {"healthy": True, "errors": []},
            ]
        )
        assert self.w.tick()["restart_cancelled"]
        assert not any(isinstance(e, tuple) and e[1] == "stop" for e in self.w.events)

    def test_stale_agent_target_keeps_native_untouched(self) -> None:
        self.w.activate()
        self.w.events.clear()
        self.w.agent = "k3s-agent.service"
        self.w.service_installed = lambda _unit: True
        with pytest.raises(RuntimeError, match="Legacy agent"):
            self.w.failback()
        assert self.w.events == []
        assert (self.w.state / "active").exists()

    def test_missing_target_keeps_native_untouched(self) -> None:
        self.w.activate()
        self.w.events.clear()
        self.w.service_installed = lambda _unit: False
        with pytest.raises(RuntimeError, match="not installed"):
            self.w.failback()
        assert self.w.events == []

    def test_failed_kubernetes_start_restores_native_immediately(self) -> None:
        self.w.activate()
        command = self.w.command

        def failed(*args: object) -> object:
            if args == ("systemctl", "start", self.w.agent):
                msg = "start failed"
                raise RuntimeError(msg)
            return command(*args)

        self.w.command = failed
        with pytest.raises(RuntimeError, match="start failed"):
            self.w.failback()
        assert self.w.running == set(MODULE.NATIVE_UNITS)
        assert (self.w.state / "active").exists()

    def test_failure_receipt_is_durable(self) -> None:
        self.w.tick()
        receipt = json.loads((self.w.state / "last_failure.json").read_text())
        assert receipt["mode"] == "kubernetes"
        assert not receipt["healthy"]
        assert (self.w.state / "last_failure.json").stat().st_mode & 0o777 == STATE_FILE_MODE


class ServiceIdentityContractTests(unittest.TestCase):
    """Tests for ServiceIdentityContractTests."""

    def test_python_and_ansible_defaults_use_current_server(self) -> None:
        assert MODULE.Watchdog({}).agent == "k3s.service"
        import yaml

        root = SOURCE.parents[4]
        defaults = yaml.safe_load(
            (root / "ansible/roles/vpn_failover/defaults/main.yml").read_text()
        )
        assert defaults["vpn_failover_k3s_unit"] == "k3s.service"
        assert set(defaults["vpn_failover_fenced_units"]) == {
            "k3s.service",
            "k3s-agent.service",
        }


if __name__ == "__main__":
    unittest.main()


class StagedReturnTests(unittest.TestCase):
    """Rehearse the staged warm-failback protocol and its fault rollbacks."""

    steps: ClassVar[tuple[str, ...]] = (
        "hold_cluster_vpn_and_ingress",
        "start_cluster",
        "verify_cluster_ready_and_native_path",
        "prepare_images_and_verify_holds",
        "stop_native",
        "verify_native_released",
        "release_cluster_workloads",
        "verify_external_cluster_tunnel",
    )
    rollback: ClassVar[tuple[str, ...]] = (
        "fence_cluster_and_verify_release",
        "ensure_native_running",
    )

    def test_staged_protocol_and_faults(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            watchdog = FakeWatchdog(directory)
            for failure in [None, *self.steps]:
                with self.subTest(failure=failure):
                    backend = mock.Mock(spec=self.steps + self.rollback)
                    if failure is None:
                        watchdog.rehearse_warm_failback(backend)
                        expected = list(self.steps)
                    else:
                        getattr(backend, failure).side_effect = RuntimeError(failure)
                        with pytest.raises(RuntimeError):
                            watchdog.rehearse_warm_failback(backend)
                        expected = list(self.steps[: self.steps.index(failure) + 1])
                        if failure != self.steps[0]:
                            expected += list(self.rollback)
                    assert [call[0] for call in backend.mock_calls] == expected

    def test_uncertain_fence_never_starts_native_writer(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            backend = mock.Mock(spec=self.steps + self.rollback)
            backend.verify_external_cluster_tunnel.side_effect = RuntimeError("timeout")
            backend.fence_cluster_and_verify_release.side_effect = RuntimeError("busy")
            with pytest.raises(RuntimeError, match="busy"):
                FakeWatchdog(directory).rehearse_warm_failback(backend)
            backend.ensure_native_running.assert_not_called()


class ReturnTransactionTests(unittest.TestCase):
    """Pin the warm-return transaction: interrupt and cooldown ordering."""

    def test_interrupted_handoff_precedes_inhibit_and_timer(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            w = FakeWatchdog(d)
            w.write("warming", {})
            w.write("inhibit", {})
            with mock.patch.object(
                w, "cancel_warm_return", return_value={"mode": "fallback"}
            ) as rollback:
                assert w.tick()["mode"] == "fallback"
                rollback.assert_called_once_with()

    def test_timer_dispatches_only_after_cooldown_and_healthy_native(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            w = FakeWatchdog(d)
            w.config["warm_return_enabled"] = True
            w.write("active", {})
            with (
                mock.patch.object(w, "activate", return_value={"healthy": True}) as native,
                mock.patch.object(w, "warm_return", return_value={"mode": "kubernetes"}) as attempt,
            ):
                assert w.tick()["return_cooldown_seconds"] == WARM_RETURN_WINDOW_SECONDS
                w.uptime += 1800
                native.return_value = {"healthy": False}
                w.tick()
                attempt.assert_not_called()
                native.return_value = {"healthy": True}
                assert w.tick()["mode"] == "kubernetes"
                attempt.assert_called_once_with()


@pytest.mark.parametrize("cold_start", [False, True])
def test_only_cold_ingress_can_retry_after_eight_seconds(
    tmp_path: Path, *, cold_start: bool
) -> None:
    import subprocess

    controller = MODULE.Watchdog({"state_dir": str(tmp_path), "listen_ports": []})
    with (
        mock.patch.object(MODULE.time, "monotonic", side_effect=[0, 0, 0, 9, 9]),
        mock.patch.object(MODULE.time, "sleep"),
        mock.patch.object(
            MODULE.subprocess, "run", side_effect=[subprocess.TimeoutExpired("probe", 8), None]
        ) as cmd,
    ):
        if cold_start:
            controller.confirm_return_path("probe", cold_start=True)
        else:
            with pytest.raises(RuntimeError, match="deadline expired"):
                controller.confirm_return_path("probe")
    assert cmd.call_count == 1 + int(cold_start)
    assert all(call.kwargs["timeout"] <= 8 for call in cmd.call_args_list)


@pytest.mark.parametrize("missing_binary", [False, True])
def test_unavailable_external_witness_is_not_a_return_receipt(
    tmp_path: Path, *, missing_binary: bool
) -> None:
    import subprocess

    controller = MODULE.Watchdog({"state_dir": str(tmp_path), "listen_ports": []})
    failure = (
        FileNotFoundError() if missing_binary else subprocess.CalledProcessError(255, "synthetic")
    )
    with (
        mock.patch.object(MODULE.subprocess, "run", side_effect=failure) as cmd,
        pytest.raises(RuntimeError, match="External VPN witness unavailable"),
    ):
        controller.confirm_return_path("synthetic")
    cmd.assert_called_once()
    receipt = json.loads(
        (tmp_path / "external-validation.json").read_text(),
    )
    assert receipt["status"] == "unavailable"


def test_empty_running_pod_list_is_not_a_guarded_writer(tmp_path: Path) -> None:
    controller = MODULE.Watchdog({"state_dir": str(tmp_path), "listen_ports": []})
    with mock.patch.object(controller, "cluster_query", return_value='{"items":[]}'):
        assert not controller.guarded_workloads(running=True)


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal"])
def test_unknown_process_with_db_inode_blocks_native_even_via_alias(
    tmp_path: Path, suffix: str
) -> None:
    import os

    db = tmp_path / "database"
    db.touch()
    target = tmp_path / (db.name + suffix)
    target.touch()
    fds = tmp_path / "proc/812/fd"
    fds.mkdir(parents=True)
    os.link(target, fds / "7")
    controller = MODULE.Watchdog({"state_dir": str(tmp_path), "databases": [str(db)]})
    with pytest.raises(RuntimeError, match="still open"):
        controller.verify_database_idle(tmp_path / "proc")
    (fds / "7").unlink()
    controller.verify_database_idle(tmp_path / "proc")


def test_writer_prestart_does_not_replace_kubernetes_fence(
    tmp_path: Path,
) -> None:
    controller = MODULE.Watchdog({"state_dir": str(tmp_path)})
    with (
        mock.patch.object(controller, "verify_database_idle") as scan,
        pytest.raises(RuntimeError, match="verified Kubernetes fencing"),
    ):
        controller.writer_guard()
    scan.assert_not_called()


@pytest.mark.parametrize(
    "variant", ["matching", "legacy", "other-inode", "writable", "missing-writer-permit"]
)
def test_opt_in_watchdog_validates_rendered_writer_admission(tmp_path: Path, variant: str) -> None:
    import subprocess

    import yaml

    def deployment(chart: str, *args: str) -> dict[str, object]:
        output = subprocess.check_output(
            [
                "helm",
                "template",
                chart,
                str(SOURCE.parents[4] / "charts" / chart),
                *args,
            ]
        )
        return cast(
            "dict[str, object]",
            next(d for d in yaml.safe_load_all(output) if d and d["kind"] == "Deployment"),
        )

    xui = deployment(
        "x-ui",
        "--set",
        "writerInterlock=" + ("false" if variant == "legacy" else "true"),
    )
    edge = deployment("traefik-edge", "--set", "warmReturnGate=true")
    spec = field_map(field_map(field_map(xui, "spec"), "template"), "spec")
    if variant == "missing-writer-permit":
        command = cast("list[str]", field_rows(spec, "containers")[0]["command"])
        command[2] = command[2].replace(" && test -f /run/vpn-owner/writer-cluster", "")
    if variant == "other-inode":
        volume = find_named(field_rows(spec, "volumes"), "writer-lock")
        host_path = field_map(volume, "hostPath")
        host_path["path"] = cast("str", host_path["path"]) + ".other"
    if variant == "writable":
        container = field_rows(spec, "containers")[0]
        mount = find_named(field_rows(container, "volumeMounts"), "writer-lock")
        mount["readOnly"] = False
    controller = MODULE.Watchdog({"state_dir": str(tmp_path), "writer_interlock": True})

    def query(*args: str) -> str:
        doc = xui if args[1] == "x-ui" else edge
        return json.dumps({"items": []} if args[3] == "pods" else doc)

    with (
        mock.patch.object(controller, "cluster_query", side_effect=query),
        mock.patch.object(controller, "service_active", return_value=False),
        mock.patch.object(controller, "processes", return_value=[]),
    ):
        assert controller.guarded_workloads() is (variant == "matching")


@pytest.mark.parametrize("enabled", [False, True])
def test_native_writer_unit_opt_in_preserves_prestart_fence(*, enabled: bool) -> None:
    import jinja2

    role = SOURCE.parents[1]
    template = jinja2.Environment(
        undefined=jinja2.StrictUndefined,
        autoescape=jinja2.select_autoescape(
            enabled_extensions=("no.jinja",), default_for_string=False, default=False
        ),
    ).from_string((role / "templates/vpn.service.j2").read_text())
    rendered = template.render(
        item={
            "name": "primary",
            "database": "/fixture/db",
            "cert": "/fixture/cert",
            "acme": "/fixture/acme",
            "runtime": "",
            "timezone": "UTC",
        },
        vpn_failover_root="/fixture/root",
        vpn_failover_state="/fixture/state",
        vpn_failover_writer_interlock=enabled,
    )
    assert (
        "ExecStartPre=/usr/bin/python3 "
        "/usr/local/sbin/homelab-vpn-failover writer_guard" in rendered
    )
    assert ("ExecStart=/writer-gate native" in rendered) is enabled
    assert ("ExecStart=/app/x-ui" in rendered) is not enabled
    lock_bind = (
        "BindReadOnlyPaths=/var/lib/homelab-vpn-owner/writer.lock:/run/vpn-owner/writer.lock"
    )
    assert (lock_bind in rendered) is enabled


@pytest.mark.parametrize(
    "override",
    ["warmReturnGate=false", "replicaCount=2", "instances.compatibility.enabled=true"],
)
def test_render_refuses_unsafe_interlock_combination(override: str) -> None:
    import subprocess

    result = subprocess.run(
        [
            "helm",
            "template",
            "x-ui",
            str(SOURCE.parents[4] / "charts/x-ui"),
            "--set",
            "writerInterlock=true",
            "--set",
            override,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode
    assert "Writer interlock" in result.stderr
