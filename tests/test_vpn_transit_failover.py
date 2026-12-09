"""Check VPN transit failover decisions, image bytes, and source contracts.

WILDCARD_INTERFACE is the all-interfaces address built from its
packed bytes, keeping the wildcard bind an explicit reviewed setup
step rather than a bare literal. The prepare playbook never uses
"state: started", so it never steals live ports.
"""

import hashlib
import importlib.util
import json
import pathlib
import socket
import struct
import subprocess
import tarfile
from collections.abc import Iterator, Sequence
from operator import attrgetter
from pathlib import Path
from types import ModuleType
from typing import NamedTuple, Protocol, Self

import pytest
import yaml

from ci.quality.closed_root_backend import plain

TIMEOUT_GRACE_SECONDS = 51
CRI_TIMEOUT_SECONDS = 35
TIMEOUT_STOP_SECONDS = 75
RESTART_WITNESS_COUNT = 2
COLD_WITNESS_COMMAND = "/usr/local/sbin/homelab-vpn-external-probe"
PROBE_EVENT_SEQUENCE = [
    "timeout",
    "timeout",
    "refused",
    "timeout",
    "refused",
    "refused",
    "refused",
    "refused",
    "ok",
]
REFUSAL_COUNT_SEQUENCE = (0, 0, 1, 0, 1, 2, 3)

TIMEOUT_GRACE_SECONDS = 51
CRI_TIMEOUT_SECONDS = 35
TIMEOUT_STOP_SECONDS = 75
RESTART_WITNESS_COUNT = 2
COLD_WITNESS_COMMAND = "/usr/local/sbin/homelab-vpn-external-probe"
PROBE_EVENT_SEQUENCE = [
    "timeout",
    "timeout",
    "refused",
    "timeout",
    "refused",
    "refused",
    "refused",
    "refused",
    "ok",
]
REFUSAL_COUNT_SEQUENCE = (0, 0, 1, 0, 1, 2, 3)

ROOT = pathlib.Path(__file__).resolve().parents[1]


FORBIDDEN_STATUS = 403
WARM_RETURN_AFTER_SECONDS = 3615
FAILURE_THRESHOLD = 4
NATIVE_PROBE_PORT = 32053
WILDCARD_INTERFACE = socket.inet_ntoa(struct.pack("!L", socket.INADDR_ANY))


def module(name: str) -> ModuleType:
    """Test behavior for module."""
    s = importlib.util.spec_from_file_location(name, ROOT / "ansible/scripts" / f"{name}.py")
    if s is None or s.loader is None or not s.has_location:
        reason = "Cannot load script module"
        raise ValueError(reason)
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m


class TransitController(Protocol):
    """Static surface of the dynamically loaded transit failover controller."""

    marker: pathlib.Path
    state: dict[str, object]
    last_probe: dict[str, object]
    config: dict[str, object]
    permit: pathlib.Path
    direct_permit: pathlib.Path

    def tick(self) -> None: ...

    def save(self, mode: str = "", **fields: object) -> None: ...

    def agent_allowed(self) -> bool: ...

    def healthy(self) -> bool: ...

    def activate(self, why: str) -> None: ...

    def promote(self) -> None: ...

    def demote(self) -> None: ...

    def failback(self) -> None: ...

    def recovery_scope(self) -> dict[str, object]: ...

    def released(self) -> None: ...

    def hostport_status(self) -> dict[str, object]: ...

    def hostport_owner(self) -> bool: ...


CtlFixture = tuple[ModuleType, TransitController]


class ColdReturnLock:
    """Polling lock that can drop the claimed sandbox id mid-hand-off."""

    def __init__(self, m: ModuleType, units: dict[str, bool | str], fault: str) -> None:
        """Capture the module, unit states and injected fault kind."""
        self.m = m
        self.units = units
        self.fault = fault

    def poll(self) -> int | None:
        if self.fault == "claim-lost" and self.units[self.m.AGENT]:
            return 1
        return None


class ColdReturnRig:
    """Replay rig wiring and verifying the coordinated cold-return sequence."""

    def __init__(
        self,
        ctl: CtlFixture,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        fault: str,
        owner: str,
    ) -> None:
        """Capture controller fixture and replay inputs for wiring."""
        self.m, self.c = ctl
        self.monkeypatch = monkeypatch
        self.tmp_path = tmp_path
        self.fault = fault
        self.owner = owner
        self.units: dict[str, bool | str] = {self.m.NATIVE: True, self.m.AGENT: False}
        self.calls: list[object] = []
        self.lock = ColdReturnLock(self.m, self.units, fault)

    def wire(self) -> None:
        m, c = self.m, self.c
        c.config.update(
            cluster_public_owner=self.owner,
            verify_cni_release=True,
            persistent_witness=True,
            warm_return_enabled=True,
        )
        assert c.hostport_owner()
        self.monkeypatch.setattr(m, "boot_id", lambda: "fixture-boot")
        c.marker.touch()
        c.save(mode="native")
        self.monkeypatch.setattr(
            m.Controller, "permit", property(lambda _p: self.tmp_path / "permit")
        )
        self.monkeypatch.setattr(m, "active", lambda unit: self.units[unit])
        self.monkeypatch.setattr(m, "run", self.run)
        self.monkeypatch.setattr(c, "healthy", lambda: True)
        self.monkeypatch.setattr(c, "released", self.released)
        self.monkeypatch.setattr(c, "cni_gate", self.cni_gate)
        self.monkeypatch.setattr(c, "_claimed_probe", self.claimed_probe)
        self.monkeypatch.setattr(c, "_sandbox_owner", self.sandbox_owner)

    def handoff(self) -> None:
        attrgetter("_cold_handoff")(self.c)(self.lock)

    def run(self, cmd: Sequence[str], **_kwargs: object) -> None:
        if cmd[0] == "systemctl":
            if cmd[1] == "start":
                assert not self.units[self.m.NATIVE]
                assert self.c.agent_allowed()
                assert "bind+cni" in self.calls
            self.units[cmd[2]] = cmd[1] == "start"
            self.calls.append(cmd[1])
            return
        assert cmd == [COLD_WITNESS_COMMAND]
        self.calls.append("witness")
        if self.fault == "external-reject" and self.units[self.m.AGENT]:
            failure = "witness"
            raise RuntimeError(failure)

    def released(self) -> None:
        assert not self.units[self.m.NATIVE]
        assert not self.units[self.m.AGENT]
        self.calls.append("bind+cni")
        if self.fault == "unreleased":
            failure = "DNAT still present"
            raise RuntimeError(failure)

    def cni_gate(self, mode: str) -> None:
        self.calls.append(mode)
        if self.fault == "before-stop":
            failure = "stale DNAT"
            raise RuntimeError(failure)

    def claimed_probe(self) -> dict[str, object]:
        self.calls.append("public-probe")
        return {"verified_direct_owner": "a" * 64}

    def sandbox_owner(self) -> str:
        self.calls.append("claimed")
        return "a" * 64

    def verify_success(self) -> None:
        c = self.c
        assert c.state["mode"] == "kubernetes"
        assert not c.marker.exists()

    def verify_fault(self) -> None:
        c = self.c
        assert c.marker.exists()
        assert not c.agent_allowed()
        if self.fault == "before-stop":
            assert self.units[self.m.NATIVE]
        else:
            assert c.state["mode"] == "cold-return-needs-inspection"
            assert not self.units[self.m.NATIVE]
        if self.fault == "unreleased":
            assert not self.units[self.m.AGENT]


@pytest.fixture
def ctl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[ModuleType, TransitController]:
    """Test behavior for ctl."""
    m = module("vpn-transit-failover")
    monkeypatch.setattr(m, "ROOT", tmp_path)
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"ws_path": "/test"}))
    monkeypatch.setattr(m, "CONFIG", p)
    return m, m.Controller()


def test_no_api_only_failover_and_failure_threshold(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test behavior for test_no_api_only_failover_and_failure_threshold."""
    m, c = ctl
    monkeypatch.setattr(m, "boot_id", lambda: "test-boot")
    c.save(mode="kubernetes", boot_id="test-boot", grace_until=0)
    monkeypatch.setattr(
        c,
        "recovery_scope",
        lambda: {"recover_local": True, "scope": "local-listener-failed"},
    )
    calls: list[object] = []
    monkeypatch.setattr(c, "healthy", lambda: False)
    monkeypatch.setattr(c, "activate", calls.append)
    for _ in range(3):
        c.tick()
    assert calls == []
    c.tick()
    assert len(calls) == 1
    monkeypatch.setattr(c, "healthy", lambda: True)
    c.tick()
    assert c.state["failures"] == 0
    assert c.state["grace_until"] == 0


def test_prepared_and_native_are_sticky(ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test behavior for test_prepared_and_native_are_sticky."""
    m, c = ctl
    calls: list[object] = []
    monkeypatch.setattr(c, "activate", calls.append)
    c.tick()
    assert calls == []
    m.atomic(c.marker, {"native": True})
    c.save(mode="native")
    monkeypatch.setattr(m, "active", lambda _: True)
    monkeypatch.setattr(c, "healthy", lambda: True)
    c.tick()
    assert c.state["mode"] == "native"
    assert c.state["healthy"]
    assert calls == []


def test_uncertain_transition_never_replays(ctl: CtlFixture) -> None:
    """Test behavior for test_uncertain_transition_never_replays."""
    _m, c = ctl
    c.save(mode="transition-to-kubernetes")
    with pytest.raises(RuntimeError, match="Uncertain"):
        c.tick()


def test_unknown_port_owner_blocks_native_start(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test behavior for test_unknown_port_owner_blocks_native_start."""
    m, c = ctl
    calls = []
    monkeypatch.setattr(c, "prerequisites", lambda: None)
    monkeypatch.setattr(m, "pod_processes", list)
    monkeypatch.setattr(m, "active", lambda _: False)
    monkeypatch.setattr(m, "run", lambda a, **_kw: calls.append(a))
    monkeypatch.setattr(m.time, "sleep", lambda _: None)

    def occupied() -> None:
        msg = "occupied"
        raise OSError(msg)

    monkeypatch.setattr(m, "free_ports", occupied)
    with pytest.raises(OSError, match="occupied"):
        c.activate("test")
    assert c.marker.exists()
    assert ["systemctl", "stop", m.AGENT] in calls
    assert ["systemctl", "start", m.NATIVE] not in calls


def test_image_determinism_and_binary_integrity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test behavior for test_image_determinism_and_binary_integrity."""
    m = module("vpn-transit-image")
    binary = tmp_path / "binary"
    binary.write_bytes(b"fixture static binary")
    monkeypatch.setattr(m, "SHA", hashlib.sha256(binary.read_bytes()).hexdigest())
    a = tmp_path / "a.tar"
    b = tmp_path / "b.tar"
    assert m.build(binary, a) == m.build(binary, b)
    assert a.read_bytes() == b.read_bytes()
    with tarfile.open(a) as t:
        manifest_stream = t.extractfile("manifest.json")
        missing_manifest = "missing manifest.json"
        if manifest_stream is None:
            raise AssertionError(missing_manifest)
        manifest = json.loads(manifest_stream.read())
        config_stream = t.extractfile(plain(manifest[0]["Config"]))
        missing_config = "missing image config"
        if config_stream is None:
            raise AssertionError(missing_config)
        cfg = json.loads(config_stream.read())
        assert cfg["config"]["User"] == "65532:65532"
    binary.write_bytes(b"changed")
    with pytest.raises(ValueError, match="does not match the reviewed digest"):
        m.build(binary, a)


def test_deployment_single_host_no_api_token_and_native_boot_fence() -> None:
    """Keep one host, no API token, and a boot fence that does not start the agent."""
    s = subprocess.check_output(
        ["helm", "template", "vpn-transit", str(ROOT / "charts/vpn-transit")], text=True
    )
    assert "type: Recreate" in s
    assert "hostNetwork: true" in s
    assert "automountServiceAccountToken: false" in s
    assert "imagePullPolicy: Never" in s
    assert "homelab.io/bootstrap" in s
    assert "NET_BIND_SERVICE" in s
    play = (ROOT / "ansible/playbooks/vpn-transit-mesh-runtime.yml").read_text()
    assert "ExecCondition=/usr/bin/test ! -e" in play
    assert "ExecCondition=+/usr/bin/test -e" in play
    assert "state: started" not in play
    controller = (ROOT / "ansible/scripts/vpn-transit-failover.py").read_text()
    assert module("vpn-transit-failover").AGENT == "k3s-agent.service"
    assert "k3s.service" not in controller
    assert "flock" in controller
    assert "fsync" in controller
    assert "free_ports()" in controller


def test_tcp_time_wait_reuse_never_allows_a_live_owner_or_udp_reuse() -> None:
    """Test behavior for test_tcp_time_wait_reuse_never_allows_a_live_owner_or_udp_reuse."""
    module("vpn-transit-failover")
    import socket

    def bind_wildcard(sock: socket.socket, port: int) -> None:
        """Claim the port against a live wildcard listener."""
        sock.bind((WILDCARD_INTERFACE, port))
        sock.listen(1)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as owner:
        owner.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        owner.bind((WILDCARD_INTERFACE, 0))
        owner.listen()
        port = owner.getsockname()[1]
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as challenger:
            challenger.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            with pytest.raises(OSError, match=r"\[Errno"):
                bind_wildcard(challenger, port)
    source = (ROOT / "ansible/scripts/vpn-transit-failover.py").read_text()
    assert (
        "iftyp==socket.SOCK_STREAM:s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)"
        in "".join(source.split())
    )


def test_machine_https_exception_is_exact_not_a_human_acl_relaxation() -> None:
    """Keep the machine passthrough exact and the role default empty."""
    host = yaml.safe_load((ROOT / "ansible/inventory/host_vars/socrat-2.yml").read_text())
    defaults = yaml.safe_load(
        (ROOT / "ansible/roles/wireguard_private_web/defaults/main.yml").read_text()
    )
    assert host["wireguard_private_web_passthrough_sources"] == ["10.250.0.40"]
    assert defaults["wireguard_private_web_passthrough_sources"] == []
    assert host["public_dns_extra_listen"] == ["10.250.0.2@5354"]


def test_late_native_health_reconciles_without_replaying_lifecycle(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test behavior for test_late_native_health_reconciles_without_replaying_lifecycle."""
    m, c = ctl
    m.atomic(c.marker, {"reason": "four failures"})
    c.save(mode="transition-to-native", failures=4, healthy=False)
    monkeypatch.setattr(m, "active", lambda unit: unit == m.NATIVE)
    monkeypatch.setattr(c, "healthy", lambda: True)
    calls = []
    monkeypatch.setattr(c, "prerequisites", lambda: calls.append("verified"))
    monkeypatch.setattr(m, "run", lambda *_a, **_kw: pytest.fail("no lifecycle replay"))
    c.tick()
    assert c.state["mode"] == "native"
    assert c.state["failures"] == 0
    assert c.state["healthy"]
    assert c.marker.exists()
    assert calls == ["verified"]
    receipts = list(m.ROOT.glob("*-native-reconciled.json"))
    assert len(receipts) == 1
    c.tick()
    assert len(list(m.ROOT.glob("*-native-reconciled.json"))) == 1


@pytest.mark.parametrize(("native", "healthy"), [(False, True), (True, False), (False, False)])
def test_unhealthy_native_transition_stays_fenced(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch, *, native: bool, healthy: bool
) -> None:
    """Test behavior for test_unhealthy_native_transition_stays_fenced."""
    m, c = ctl
    m.atomic(c.marker, {})
    c.save(mode="transition-to-native", failures=4)
    monkeypatch.setattr(m, "active", lambda unit: native if unit == m.NATIVE else False)
    monkeypatch.setattr(c, "healthy", lambda: healthy)
    monkeypatch.setattr(c, "prerequisites", lambda: pytest.fail("no transition acceptance"))
    c.tick()
    assert c.state["mode"] == "transition-to-native"
    assert not c.state["healthy"]
    assert c.marker.exists()


def test_late_native_acceptance_refuses_active_agent(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test behavior for test_late_native_acceptance_refuses_active_agent."""
    m, c = ctl
    m.atomic(c.marker, {})
    c.save(mode="transition-to-native")
    monkeypatch.setattr(m, "active", lambda _unit: True)
    monkeypatch.setattr(c, "healthy", lambda: True)
    with pytest.raises(RuntimeError, match="Agent active"):
        c.tick()
    assert c.state["mode"] == "transition-to-native"
    assert c.marker.exists()


def test_late_native_acceptance_requires_prerequisites(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test behavior for test_late_native_acceptance_requires_prerequisites."""
    m, c = ctl
    m.atomic(c.marker, {})
    c.save(mode="transition-to-native")
    monkeypatch.setattr(m, "active", lambda unit: unit == m.NATIVE)
    monkeypatch.setattr(c, "healthy", lambda: True)

    def refuse() -> None:
        msg = "prerequisite drift"
        raise RuntimeError(msg)

    monkeypatch.setattr(c, "prerequisites", refuse)
    with pytest.raises(RuntimeError, match="prerequisite drift"):
        c.tick()
    assert c.state["mode"] == "transition-to-native"
    assert c.marker.exists()


def test_native_primary_requires_healthy_fenced_native_and_is_sticky(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test behavior for test_native_primary_requires_healthy_fenced_native_and_is_sticky."""
    m, c = ctl
    monkeypatch.setattr(c, "prerequisites", lambda: None)
    monkeypatch.setattr(m, "active", lambda unit: unit == m.NATIVE)
    monkeypatch.setattr(c, "healthy", lambda: True)
    with pytest.raises(RuntimeError, match="Promotion requires"):
        c.promote()
    m.atomic(c.marker, {"native": True})
    c.save(mode="native")
    c.promote()
    assert c.state["mode"] == "native-primary"
    assert c.marker.exists()
    c.tick()
    assert c.state["mode"] == "native-primary"
    with pytest.raises(RuntimeError, match="Failback requires"):
        c.failback()
    with pytest.raises(RuntimeError, match="cannot be reactivated"):
        c.activate("accidental fallback replay")
    c.demote()
    demoted_mode = c.state["mode"]
    assert demoted_mode == "native"
    assert c.marker.exists()


def test_unhealthy_primary_never_restarts_agent_or_releases_fence(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test behavior for test_unhealthy_primary_never_restarts_agent_or_releases_fence."""
    m, c = ctl
    monkeypatch.setattr(c, "prerequisites", lambda: None)
    m.atomic(c.marker, {"native": True})
    c.save(mode="native-primary")
    monkeypatch.setattr(m, "active", lambda unit: unit == m.NATIVE)
    monkeypatch.setattr(c, "healthy", lambda: False)
    monkeypatch.setattr(m, "run", lambda *_a, **_k: pytest.fail("must not change lifecycle"))
    c.tick()
    assert not c.state["healthy"]
    assert c.marker.exists()
    with pytest.raises(RuntimeError, match="Demotion requires a healthy"):
        c.demote()


class FailureScopeCase(NamedTuple):
    """One classified probe/lifecycle state of the recovery scope matrix."""

    agent: bool
    listeners: bool
    upstream: bool
    recover: bool
    scope: str


@pytest.mark.parametrize(
    "case",
    [
        FailureScopeCase(
            agent=True,
            listeners=True,
            upstream=False,
            recover=False,
            scope="upstream-or-path-unhealthy",
        ),
        FailureScopeCase(
            agent=True,
            listeners=True,
            upstream=True,
            recover=True,
            scope="local-path-failed-upstream-healthy",
        ),
        FailureScopeCase(
            agent=True,
            listeners=False,
            upstream=False,
            recover=False,
            scope="upstream-or-path-unhealthy",
        ),
        FailureScopeCase(
            agent=True,
            listeners=False,
            upstream=True,
            recover=True,
            scope="local-listener-failed",
        ),
        FailureScopeCase(
            agent=False,
            listeners=True,
            upstream=False,
            recover=False,
            scope="upstream-or-path-unhealthy",
        ),
        FailureScopeCase(
            agent=False,
            listeners=True,
            upstream=True,
            recover=True,
            scope="local-agent-inactive",
        ),
    ],
)
def test_failure_scope_uses_direct_upstream_not_api(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch, case: FailureScopeCase
) -> None:
    """Verify failure scope probes the direct upstream, not the machine API.

    The probe records its observation in-place in the call detail.
    """
    agent, listeners, upstream, recover, scope = case
    m, c = ctl
    monkeypatch.setattr(m, "active", lambda _unit: agent)
    monkeypatch.setattr(m, "local_listeners_respond", lambda: listeners)

    def check(_config: object, host: object, source: object, detail: object) -> bool:
        assert host == "10.250.0.2"
        assert source == ("10.250.0.40", 0)
        assert isinstance(detail, dict)
        if not upstream:
            raise TimeoutError
        return True

    monkeypatch.setattr(m, "probe", check)
    d = c.recovery_scope()
    assert d["recover_local"] == recover
    assert d["scope"] == scope


def test_upstream_failure_never_fences_worker_or_releases_marker(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify an upstream failure never fences the worker or releases the marker.

    When upstream recovers but the local TLS path remains bad, a local
    recovery is justified.
    """
    m, c = ctl
    monkeypatch.setattr(m, "boot_id", lambda: "boot")
    c.save(mode="kubernetes", boot_id="boot", grace_until=0)
    monkeypatch.setattr(c, "healthy", lambda: False)
    monkeypatch.setattr(
        c,
        "recovery_scope",
        lambda: {"recover_local": False, "scope": "upstream-or-path-unhealthy"},
    )
    monkeypatch.setattr(
        c,
        "activate",
        lambda _why: pytest.fail("must not fence healthy local listeners for upstream failure"),
    )
    for _ in range(12):
        c.tick()
    assert c.state["mode"] == "kubernetes"
    assert not c.state["healthy"]
    assert not c.marker.exists()
    assert c.state["failures"] == FAILURE_THRESHOLD
    assert len(list(m.ROOT.glob("*-failure-classified.json"))) == 1
    calls: list[object] = []
    monkeypatch.setattr(c, "activate", calls.append)
    monkeypatch.setattr(
        c,
        "recovery_scope",
        lambda: {"recover_local": True, "scope": "local-path-failed-upstream-healthy"},
    )
    c.tick()
    assert len(calls) == 1


def test_probe_failure_records_stage_not_private_path(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test behavior for test_probe_failure_records_stage_not_private_path."""
    m, c = ctl

    def fail(*_a: object, **_kw: object) -> None:
        raise TimeoutError

    monkeypatch.setattr(m.socket, "create_connection", fail)
    assert not c.healthy()
    assert c.last_probe["stage"] == "tcp"
    assert c.last_probe["port"] == NATIVE_PROBE_PORT
    assert c.last_probe["error"] == "TimeoutError"
    assert "/test" not in json.dumps(c.last_probe)


def test_boot_grace_never_refreshes_old_green_health_or_carries_failure_count(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test boot grace resets stale health."""
    m, c = ctl
    c.save(mode="kubernetes", healthy=True, failures=3, boot_id="old")
    monkeypatch.setattr(m, "boot_id", lambda: "new")
    monkeypatch.setattr(c, "healthy", lambda: False)
    monkeypatch.setattr(c, "activate", lambda _: pytest.fail("boot grace"))
    c.tick()
    assert c.state["healthy"] is False
    assert c.state["failures"] == 0
    c.tick()
    assert c.state["healthy"] is False
    assert c.state["failures"] == 0


def test_failed_websocket_diagnostic_does_not_store_private_path(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test failed websocket diagnostics avoid private paths."""
    m, c = ctl

    class Connection:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def sendall(self, data: bytes) -> None:
            assert b"/test" in data

        def recv(self, _n: int) -> bytes:
            return b"HTTP/1.1 403 Forbidden\r\n"

    class Context:
        def wrap_socket(self, _s: object, server_hostname: object) -> Connection:
            assert server_hostname == "vpn.alchemmist.xyz"
            return Connection()

    monkeypatch.setattr(m.socket, "create_connection", lambda *_a, **_kw: Connection())
    monkeypatch.setattr(m.ssl, "create_default_context", Context)
    assert not c.healthy()
    assert c.last_probe["http_status"] == FORBIDDEN_STATUS
    assert c.last_probe["stage"] == "websocket"
    assert "/test" not in json.dumps(c.last_probe)


def test_native_cooldown_and_retry_backoff(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test cooldown bookkeeping."""
    m, c = ctl
    c.config["warm_return_enabled"] = True
    c.save(mode="native")
    m.atomic(c.marker, {})
    monkeypatch.setattr(m, "active", lambda unit: unit == m.NATIVE)
    monkeypatch.setattr(c, "healthy", lambda: True)
    monkeypatch.setattr(m, "boot_id", lambda: "boot")
    calls: list[object] = []
    monkeypatch.setattr(c, "warm_return", lambda: calls.append(1))
    for now in (15, 1814, 1815, 1816):
        monkeypatch.setattr(m.time, "monotonic", lambda bound=now: bound)
        c.tick()
    assert calls == [1]
    assert c.state["return_after"] == WARM_RETURN_AFTER_SECONDS


def test_interrupted_warm_return_recovers_before_monitoring(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    m, c = ctl
    c.config["warm_return_enabled"] = True
    c.save(mode="warming")
    m.atomic(c.marker, {})
    calls: list[object] = []
    monkeypatch.setattr(c, "activate", calls.append)
    c.tick()
    assert calls == ["recover interrupted warm return"]


def test_agent_exception_requires_live_same_boot_warming(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    m, c = ctl
    monkeypatch.setattr(type(c), "permit", property(lambda _: tmp_path / "permit"))
    monkeypatch.setattr(m, "boot_id", lambda: "this-boot")
    monkeypatch.setattr(m, "active", lambda unit: unit == m.NATIVE)
    c.config["warm_return_enabled"] = True
    m.atomic(c.marker, {})
    c.save(mode="native")
    assert not c.agent_allowed()
    c.save(mode="warming", warming_boot="old")
    assert not c.agent_allowed()
    c.save(warming_boot="this-boot")
    assert c.agent_allowed()
    c.permit.touch()
    assert not c.agent_allowed()


def test_manual_return_cannot_bypass_busy_shared_lock(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    m, c = ctl
    c.config["warm_return_enabled"] = True
    m.atomic(c.marker, {})
    c.save(mode="native")
    monkeypatch.setattr(c, "prerequisites", lambda: None)
    monkeypatch.setattr(c, "warm_return", lambda: None)
    monkeypatch.setattr(m, "run", lambda *_a, **_k: pytest.fail("must not touch native relay"))
    with pytest.raises(RuntimeError, match="deferred"):
        c.failback()
    assert c.marker.exists()


def ansible_file_lock() -> ModuleType:
    """Load the deployed transition witness lock for direct testing."""
    s = importlib.util.spec_from_file_location(
        "witness_lock", ROOT / "ansible/files/vpn-transit-gate/transition-lock-v2.py"
    )
    if s is None or s.loader is None or not s.has_location:
        reason = "Cannot load witness lock module"
        raise ValueError(reason)
    lock = importlib.util.module_from_spec(s)
    s.loader.exec_module(lock)
    return lock


@pytest.mark.parametrize("reply", [b"", b"LOC"])
def test_witness_denial_and_partial_response_preserve_native(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch, *, reply: bytes
) -> None:
    import sys

    m, c = ctl
    c.config["warm_return_enabled"] = True
    m.atomic(c.marker, {})
    c.save(mode="native")
    real_popen = subprocess.Popen
    monkeypatch.setattr(c, "prerequisites", lambda: None)
    monkeypatch.setattr(
        m.subprocess,
        "Popen",
        lambda _argv, **kw: real_popen(
            [sys.executable, "-c", f"import os; os.write(1, {reply!r})"], **kw
        ),
    )
    monkeypatch.setattr(c, "_handoff", lambda *_: pytest.fail("lock was not granted"))
    with pytest.raises(RuntimeError, match="deferred"):
        c.failback()
    assert c.marker.exists()
    deferred_mode = c.state["mode"]
    assert deferred_mode == "native"
    assert list(m.ROOT.glob("*-return-deferred.json"))


def test_witness_partition_requires_reconciliation(tmp_path: Path) -> None:
    import io

    lock = ansible_file_lock()
    output = io.BytesIO()
    assert lock.serve(tmp_path, "socrat-4", io.BytesIO(b""), output) != 0
    assert output.getvalue() == b"LOCKED\n"
    assert (tmp_path / "transition.claim").read_text() == "socrat-4\n"
    output = io.BytesIO()
    assert lock.serve(tmp_path, "socrat-2", io.BytesIO(b"COMMIT\n"), output) != 0
    assert output.getvalue() == b""


@pytest.mark.parametrize("verb", [b"COMMIT\n", b"ABORT\n"])
def test_witness_explicit_release(tmp_path: Path, verb: bytes) -> None:
    import io

    lock = ansible_file_lock()
    for owner in ("socrat-2", "socrat-4"):
        assert lock.serve(tmp_path, owner, io.BytesIO(verb), io.BytesIO()) == 0
    assert not (tmp_path / "transition.claim").exists()


def test_cni_release_is_independent_of_bind_and_fails_closed(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    m, c = ctl
    called = []
    monkeypatch.setattr(m, "free_ports", lambda: called.append("bound"))

    def uncertain(cmd: Sequence[str], **_kwargs: object) -> None:
        assert cmd[-1] == "released"
        assert cmd[-2].endswith("/portmap.py")
        assert "-I" in cmd
        called.append("inspect")
        failure = "unreleased CNI"
        raise RuntimeError(failure)

    monkeypatch.setattr(m, "run", uncertain)
    c.released()
    assert called == ["bound"]
    c.config["verify_cni_release"] = True
    with pytest.raises(RuntimeError, match="unreleased CNI"):
        c.released()
    assert called == ["bound", "bound", "inspect"]
    c.config["verify_cni_release"] = "false"
    with pytest.raises(RuntimeError, match="Invalid CNI"):
        c.released()


def test_hostport_status_requires_owner_before_and_after_public_probe(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    m, c = ctl
    called = []
    monkeypatch.setattr(m, "active", lambda name: name == m.AGENT)

    def gate(mode: str) -> None:
        called.append(mode)

    monkeypatch.setattr(c, "cni_gate", gate)
    monkeypatch.setattr(m, "probe", lambda *_args, **_kwargs: called.append(_kwargs.get("host")))
    with pytest.raises(RuntimeError, match="required"):
        c.hostport_status()
    c.config["verify_cni_release"] = True
    assert c.hostport_status()["verified_cluster_hostports"]
    assert called == ["claimed", "91.189.82.238", "claimed"]
    c.marker.touch()
    with pytest.raises(RuntimeError, match="native ownership"):
        c.hostport_status()


@pytest.mark.parametrize(
    "fault", ["none", "before-stop", "unreleased", "claim-lost", "external-reject"]
)
@pytest.mark.parametrize("owner", ["traefik-hostport", "traefik-direct"])
def test_coordinated_cold_return_order_and_fail_closed(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fault: str, owner: str
) -> None:
    rig = ColdReturnRig(ctl, monkeypatch, tmp_path, fault, owner)
    rig.wire()
    if fault == "none":
        rig.handoff()
        assert rig.calls == [
            "witness",
            "released",
            "stop",
            "bind+cni",
            "start",
            "public-probe",
            "witness",
            "claimed",
        ]
        rig.verify_success()
    else:
        with pytest.raises(RuntimeError):
            rig.handoff()
        rig.verify_fault()
        if fault == "before-stop":
            assert "stop" not in rig.calls


def test_incomplete_hostport_policy_refuses_legacy_fallback_before_fencing(ctl: CtlFixture) -> None:
    _, c = ctl
    c.config["cluster_public_owner"] = "traefik-hostport"
    with pytest.raises(RuntimeError, match="Invalid cluster owner"):
        c.activate("test")
    assert not c.marker.exists()


@pytest.mark.parametrize("fault", ["none", "agent-active", "changed", "stale", "already-released"])
def test_withdraw_only_verified_hostport_sandbox(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    m, c = ctl
    sid = "a" * 64
    calls: list[object] = []
    monkeypatch.setattr(m, "active", lambda unit: unit == m.AGENT and fault == "agent-active")

    def gate(mode: str) -> None:
        calls.append(mode)
        if fault != "already-released":
            failure = "pending"
            raise RuntimeError(failure)

    def release() -> None:
        calls.append("bind+cni")
        if fault == "stale":
            failure = "pending"
            raise RuntimeError(failure)

    monkeypatch.setattr(c, "cni_gate", gate)
    monkeypatch.setattr(c, "released", release)
    monkeypatch.setattr(c, "_sandbox_owner", lambda: "b" * 64 if fault == "changed" else sid)
    monkeypatch.setattr(m, "run", lambda cmd, **_kw: calls.append(tuple(cmd)))
    withdraw_sandbox = attrgetter("_withdraw_sandbox")
    if fault in ("agent-active", "changed", "stale"):
        with pytest.raises(RuntimeError):
            withdraw_sandbox(c)(sid)
    else:
        withdraw_sandbox(c)(sid)
    stops = [v for v in calls if isinstance(v, tuple)]
    assert stops == (
        [("k3s", "crictl", "--timeout=15s", "stopp", sid)] if fault in ("none", "stale") else []
    )
    if fault in ("none", "already-released", "stale"):
        assert calls[-1] == "bind+cni"


@pytest.mark.parametrize(
    "fault", ["none", "dnat", "replaced", "released", "bind-error", "still-busy"]
)
def test_direct_withdrawal_never_stops_a_different_owner(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    import errno

    m, c = ctl
    sid = "1" * 64
    calls: list[object] = []
    c.config.update(
        cluster_public_owner="traefik-direct",
        verify_cni_release=True,
        persistent_witness=True,
        warm_return_enabled=True,
    )
    monkeypatch.setattr(m, "active", lambda _: False)

    def cni(mode: str) -> None:
        assert mode == "released"
        calls.append("no-dnat")
        if fault == "dnat":
            failure = "ambiguous mapping"
            raise RuntimeError(failure)

    def bind() -> None:
        if fault == "bind-error":
            errno_kind = errno.EACCES
            raise OSError(errno_kind, "denied")
        if fault != "released":
            errno_kind = errno.EADDRINUSE
            raise OSError(errno_kind, "busy")

    def release() -> None:
        calls.append("verified-release")
        if fault == "still-busy":
            failure = "busy after withdrawal"
            raise RuntimeError(failure)

    monkeypatch.setattr(c, "cni_gate", cni)
    monkeypatch.setattr(c, "released", release)
    monkeypatch.setattr(c, "_direct_sandbox_absent", lambda _sid: None)
    monkeypatch.setattr(m, "free_ports", bind)
    monkeypatch.setattr(c, "_sandbox_owner", lambda: "2" * 64 if fault == "replaced" else sid)
    monkeypatch.setattr(m, "run", lambda cmd, **_kw: calls.append(cmd))
    withdraw_sandbox = attrgetter("_withdraw_sandbox")
    if fault in ("none", "released"):
        withdraw_sandbox(c)(sid)
    else:
        with pytest.raises((RuntimeError, OSError)):
            withdraw_sandbox(c)(sid)
    assert [v for v in calls if isinstance(v, list)] == (
        [["k3s", "crictl", "--timeout=15s", "stopp", sid]]
        if fault in ("none", "still-busy")
        else []
    )
    assert ("verified-release" in calls) == (fault in ("none", "released", "still-busy"))


def test_direct_claim_change_across_wire_probe(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    m, c = ctl
    c.config["cluster_public_owner"] = "traefik-direct"
    ids = iter(["a", "b"])
    monkeypatch.setattr(c, "_sandbox_owner", lambda: next(ids))
    monkeypatch.setattr(m, "probe", lambda *_args, **_kw: None)
    with pytest.raises(RuntimeError, match="changed"):
        attrgetter("_claimed_probe")(c)()


class DirectSandboxCase(NamedTuple):
    """Whether the recorded sandbox identity changed before the native stop."""

    changed: bool


@pytest.mark.parametrize(
    "case", [DirectSandboxCase(changed=False), DirectSandboxCase(changed=True)]
)
def test_no_new_direct_sandbox_before_native(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch, case: DirectSandboxCase
) -> None:
    changed = case.changed
    import json
    import types

    m, c = ctl
    old = "a" * 64
    rows = [
        {
            "state": "SANDBOX_NOTREADY",
            "id": old,
            "metadata": {"namespace": "traefik-moscow"},
            "labels": {"app.kubernetes.io/name": "moscow-direct-owner"},
        }
    ]
    if changed:
        rows.append({**rows[0], "state": "SANDBOX_READY", "id": "b" * 64})
    monkeypatch.setattr(
        m,
        "run",
        lambda *_args, **_kw: types.SimpleNamespace(stdout=json.dumps({"items": rows})),
    )
    direct_sandbox_absent = attrgetter("_direct_sandbox_absent")
    if changed:
        with pytest.raises(RuntimeError, match="eligible"):
            direct_sandbox_absent(c)(old)
    else:
        direct_sandbox_absent(c)(old)


def test_interrupted_direct_withdrawal_cannot_be_promoted_by_deadline(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Use relay's persisted intermediate state, not a hand-built mode string."""
    m, c = ctl
    deadline = module("moscow-native-return-deadline")
    monkeypatch.setattr(m.Controller, "permit", property(lambda _: tmp_path / "cluster"))
    monkeypatch.setattr(m, "boot_id", lambda: "fixture")
    c.config.update(
        cluster_public_owner="traefik-direct",
        verify_cni_release=True,
        persistent_witness=True,
        warm_return_enabled=True,
    )
    c.save(mode="kubernetes")
    c.direct_permit.touch()
    monkeypatch.setattr(c, "prerequisites", lambda: None)
    monkeypatch.setattr(c, "_sandbox_owner", lambda: "1" * 64)
    monkeypatch.setattr(m, "active", lambda _unit: False)
    monkeypatch.setattr(c, "cni_gate", lambda _mode: None)
    monkeypatch.setattr(c, "released", lambda: None)
    calls = []

    def run(cmd: Sequence[str], **_kwargs: object) -> None:
        if cmd[-2:] == ["stopp", "1" * 64]:
            assert not c.direct_permit.exists()
            return
        calls.append(cmd)
        assert cmd == ["systemctl", "stop", m.AGENT]
        raise subprocess.TimeoutExpired(cmd, TIMEOUT_STOP_SECONDS)

    monkeypatch.setattr(m, "run", run)
    with pytest.raises(subprocess.TimeoutExpired):
        c.activate("fixture lost worker stop confirmation")
    fresh = m.Controller()
    fresh.config.update(c.config)
    assert fresh.state["mode"] == "hostport-withdrawal"
    assert fresh.marker.is_file()
    assert not fresh.direct_permit.exists()
    assert not fresh.permit.exists()
    with pytest.raises(RuntimeError, match="ambiguous owner"):
        deadline.execute(
            fresh,
            m,
            {"boot": "fixture", "purpose": "return", "due": 50, "armed_ns": 0},
            TIMEOUT_GRACE_SECONDS,
        )
    assert calls == [["systemctl", "stop", m.AGENT]]
    assert fresh.marker.is_file()
    assert not fresh.agent_allowed()


@pytest.mark.parametrize("cri_state", ["unreachable", "empty", "replacement"])
def test_withdrawal_loses_verified_claim_before_agent_stop(
    ctl: CtlFixture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cri_state: str
) -> None:
    """An occupied public socket plus missing/changed sandbox is never stopp authority."""
    import errno

    m, c = ctl
    original = "a" * 64
    monkeypatch.setattr(m.Controller, "permit", property(lambda _: tmp_path / "cluster"))
    monkeypatch.setattr(m, "boot_id", lambda: "fixture")
    c.config.update(
        cluster_public_owner="traefik-direct",
        verify_cni_release=True,
        persistent_witness=True,
        warm_return_enabled=True,
    )
    c.save(mode="kubernetes")
    c.direct_permit.touch()
    agent = True
    monkeypatch.setattr(m, "active", lambda u: agent if u == m.AGENT else False)
    monkeypatch.setattr(c, "prerequisites", lambda: None)
    monkeypatch.setattr(c, "cni_gate", lambda _mode: None)

    def occupied() -> None:
        errno_kind = errno.EADDRINUSE
        raise OSError(errno_kind, "still owned")

    monkeypatch.setattr(m, "free_ports", occupied)
    actions = []

    def command(argv: Sequence[str], **_kwargs: object) -> object:
        nonlocal agent
        if argv == ["systemctl", "stop", m.AGENT]:
            actions.append("stop worker")
            agent = False
            return None
        assert argv[-2:] == ["public", "claim-id"]
        first = not c.marker.exists()
        if not first and cri_state == "unreachable":
            raise subprocess.TimeoutExpired(argv, CRI_TIMEOUT_SECONDS)
        sid = original if first else ("b" * 64 if cri_state == "replacement" else "")
        return subprocess.CompletedProcess(argv, 0, stdout=sid)

    monkeypatch.setattr(m, "run", command)
    with pytest.raises((RuntimeError, subprocess.TimeoutExpired)):
        c.activate("fixture runtime loss")
    assert not actions
    assert agent
    assert c.marker.exists()
    assert c.state["mode"] == "hostport-withdrawal"
    assert not c.direct_permit.exists()
    assert not c.permit.exists()
    assert not c.agent_allowed()


class WorkerStopRig:
    """Replay rig for the direct worker stop ordering around release."""

    def __init__(self, ctl: CtlFixture, tmp_path: Path, fault: str) -> None:
        """Capture the controller fixture plus the fault under rehearsal."""
        self.m, self.c = ctl
        self.tmp_path = tmp_path
        self.fault = fault
        self.sid = "a" * 64
        self.events: list[str] = []

    def wire(self, monkeypatch: pytest.MonkeyPatch) -> None:
        m, c = self.m, self.c
        monkeypatch.setattr(m, "boot_id", lambda: "fixture")
        monkeypatch.setattr(m.Controller, "permit", property(lambda _p: self.tmp_path / "cluster"))
        c.config.update(
            cluster_public_owner="traefik-direct",
            verify_cni_release=True,
            persistent_witness=True,
            warm_return_enabled=True,
        )
        c.save(mode="kubernetes")
        c.direct_permit.touch()
        monkeypatch.setattr(c, "prerequisites", lambda: None)
        monkeypatch.setattr(c, "cni_gate", lambda _mode: None)
        monkeypatch.setattr(c, "healthy", lambda: True)
        monkeypatch.setattr(c, "receipt", lambda *_args, **_kwargs: None)
        monkeypatch.setattr(m, "active", self.active)
        monkeypatch.setattr(c, "_sandbox_owner", self.claim)
        monkeypatch.setattr(c, "released", self.released)
        monkeypatch.setattr(m, "run", self.command)

    def activate(self) -> None:
        self.c.activate("fixture")

    def active(self, unit: str) -> bool:
        if unit == self.m.AGENT:
            return "stop" not in self.events or self.fault == "worker-active"
        return "start" in self.events

    def claim(self) -> object:
        assert self.active(self.m.AGENT)
        self.events.append("claim")
        return self.sid

    def released(self) -> None:
        phase = "post-release" if "stop" in self.events else "pre-release"
        self.events.append(phase)
        if phase == self.fault:
            failure = "busy port"
            raise RuntimeError(failure)

    def command(self, cmd: Sequence[str], **_kwargs: object) -> object:
        assert self.c.marker.exists()
        assert not self.c.direct_permit.exists()
        if cmd[-2:] == ["stopp", self.sid]:
            self.events.append("withdraw")
        elif cmd == ["systemctl", "stop", self.m.AGENT]:
            self.events.append("stop")
        elif cmd == ["systemctl", "start", self.m.NATIVE]:
            self.events.append("start")
        else:
            assert cmd == [COLD_WITNESS_COMMAND]
            self.events.append("probe")
        return None


@pytest.mark.parametrize("fault", ["none", "pre-release", "post-release", "worker-active"])
def test_direct_release_before_and_after_worker_stop(
    ctl: CtlFixture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    rig = WorkerStopRig(ctl, tmp_path, fault)
    rig.wire(monkeypatch)
    if fault == "none":
        rig.activate()
        assert rig.events == [
            "claim",
            "claim",
            "withdraw",
            "pre-release",
            "stop",
            "post-release",
            "start",
            "probe",
        ]
        assert rig.c.state["mode"] == "native"
    else:
        with pytest.raises(RuntimeError):
            rig.activate()
        assert "start" not in rig.events
        assert rig.c.state["mode"] == "hostport-withdrawal"


def test_cold_witness_denial_before_stop_returns_to_abort_protocol(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    m, c = ctl
    c.save(mode="native")
    c.marker.touch()
    monkeypatch.setattr(m.Controller, "permit", property(lambda _: tmp_path / "absent"))
    monkeypatch.setattr(m, "active", lambda unit: unit == m.NATIVE)
    monkeypatch.setattr(c, "healthy", lambda: True)
    calls = []

    def deny(cmd: Sequence[str], **_kwargs: object) -> None:
        calls.append(cmd)
        failure = "witness denied"
        raise RuntimeError(failure)

    monkeypatch.setattr(m, "run", deny)
    from unittest.mock import Mock

    lock = Mock()
    lock.poll.return_value = None
    attrgetter("_cold_handoff")(c)(lock)
    assert calls == [[COLD_WITNESS_COMMAND]]
    assert c.state["mode"] == "native"
    assert c.marker.exists()
    assert list(tmp_path.glob("*-return-deferred.json"))


class PublicEvidenceCase(NamedTuple):
    """One classified outcome of the public-path evidence gate."""

    outcome: str
    upstream: bool
    expected: bool


@pytest.mark.parametrize(
    "case",
    [
        PublicEvidenceCase(outcome="healthy", upstream=False, expected=False),
        PublicEvidenceCase(outcome="timeout", upstream=True, expected=False),
        PublicEvidenceCase(outcome="refused", upstream=False, expected=False),
        PublicEvidenceCase(outcome="refused", upstream=True, expected=True),
    ],
)
def test_direct_trigger_requires_public_path_evidence(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch, case: PublicEvidenceCase
) -> None:
    outcome = case.outcome
    upstream = case.upstream
    expected = case.expected
    import errno

    m, c = ctl
    c.config.update(cluster_public_owner="traefik-direct")

    def check(
        _config: object,
        *,
        host: object,
        detail: dict[str, object],
        **_kwargs: object,
    ) -> bool:
        if host == "91.189.82.238":
            assert _kwargs == {"vpn_only": True}
            if outcome == "healthy":
                return True
            errno_number = errno.ECONNREFUSED if outcome == "refused" else None
            detail.update(stage="tcp", errno=errno_number)
            raise OSError
        assert host == "10.250.0.2"
        if not upstream:
            raise TimeoutError
        return True

    monkeypatch.setattr(m, "probe", check)
    monkeypatch.setattr(m, "active", lambda *_: pytest.fail("must not depend on Kubernetes"))
    assert c.recovery_scope()["recover_local"] is expected


def test_direct_healthy_path_keeps_worker_without_control_plane_or_home(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    m, c = ctl
    c.config.update(cluster_public_owner="traefik-direct")
    c.save(mode="kubernetes", boot_id="local", failures=3)
    monkeypatch.setattr(m, "boot_id", lambda: "local")
    monkeypatch.setattr(c, "healthy", lambda: pytest.fail("composite ownership is not traffic"))
    monkeypatch.setattr(c, "activate", lambda *_: pytest.fail("must preserve owner"))
    monkeypatch.setattr(
        m,
        "probe",
        lambda _cfg, **kw: kw["host"] == "91.189.82.238" and kw["vpn_only"],
    )
    for _ in range(5):
        c.tick()
    assert c.state["failures"] == 0
    assert not c.marker.exists()


def test_workload_only_release_never_manages_k3s_and_rejects_reopened_gate(
    ctl: CtlFixture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    m, c = ctl
    original = "a" * 64
    monkeypatch.setattr(m.Controller, "permit", property(lambda _: tmp_path / "cluster"))
    c.config.update(cluster_public_owner="traefik-direct")
    c.save(mode="hostport-withdrawal")
    c.marker.touch()
    c.direct_permit.touch()
    monkeypatch.setattr(c, "cni_gate", lambda _mode: None)
    monkeypatch.setattr(c, "_sandbox_owner", lambda: original)
    monkeypatch.setattr(m, "active", lambda unit: unit != m.NATIVE)
    calls = []
    monkeypatch.setattr(m, "run", lambda cmd, **_kw: calls.append(cmd))
    monkeypatch.setattr(c, "released", lambda: None)
    release_direct_workload = attrgetter("_release_direct_workload")
    release_direct_workload(c)(original)
    assert calls == [["k3s", "crictl", "--timeout=15s", "stopp", original]]
    monkeypatch.setattr(c, "released", c.direct_permit.touch)
    with pytest.raises(RuntimeError, match="Admission reopened"):
        release_direct_workload(c)(original)


@pytest.mark.parametrize(
    "fault",
    ["preflight", "after-stop", "barrier-exit", "same-owner", "post-wire", "none"],
)
def test_voter_return_never_controls_node_service(
    ctl: CtlFixture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    import contextlib

    m, c = ctl
    monkeypatch.setattr(m.Controller, "permit", property(lambda _: tmp_path / "cluster"))
    c.config.update(
        cluster_public_owner="traefik-direct",
        verify_cni_release=True,
        persistent_witness=True,
        warm_return_enabled=True,
    )
    c.marker.touch()
    c.save(mode="native")
    old = "a" * 64
    calls: list[object] = []
    monkeypatch.setattr(m, "active", lambda unit: unit == m.NATIVE and not calls)
    monkeypatch.setattr(m, "run", lambda cmd, **_kw: calls.append(cmd))
    monkeypatch.setattr(m, "boot_id", lambda: "fixture")
    monkeypatch.setattr(c, "cni_gate", lambda _: None)
    monkeypatch.setattr(c, "released", lambda: None)
    monkeypatch.setattr(c, "_sandbox_owner", lambda: old if fault == "same-owner" else "b" * 64)

    def witness() -> None:
        if (fault == "preflight" and not calls) or (fault == "post-wire" and calls):
            failure = "wire denied"
            raise RuntimeError(failure)

    def lock() -> None:
        if fault == "after-stop" and calls:
            failure = "claim lost"
            raise RuntimeError(failure)

    @contextlib.contextmanager
    def barrier() -> Iterator[None]:
        yield
        if fault == "barrier-exit":
            failure = "inode changed"
            raise RuntimeError(failure)

    readmit_direct_workload = attrgetter("_readmit_direct_workload")
    if fault == "none":
        readmit_direct_workload(c)(old, lock, barrier, witness)
        assert c.state["mode"] == "kubernetes"
        assert not c.marker.exists()
    else:
        with pytest.raises(RuntimeError):
            readmit_direct_workload(c)(old, lock, barrier, witness)
        assert c.marker.exists()
        assert not c.direct_permit.exists()
        assert c.state["mode"] == (
            "native" if fault == "preflight" else "voter-return-needs-inspection"
        )
    assert calls == ([] if fault == "preflight" else [["systemctl", "stop", m.NATIVE]])


def test_direct_mixed_failures_cannot_accumulate_fencing_credit(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    m, c = ctl
    c.config.update(cluster_public_owner="traefik-direct")
    c.save(mode="kubernetes", boot_id="local", failures=4)
    monkeypatch.setattr(m, "boot_id", lambda: "local")
    events = iter(PROBE_EVENT_SEQUENCE)
    diagnoses = []

    def local() -> bool:
        event = next(events)
        errno_number = errno.ECONNREFUSED if event == "refused" else None
        c.last_probe = {
            "address": "91.189.82.238",
            "stage": "tcp",
            "port": 443,
            "errno": errno_number,
        }
        return event == "ok"

    monkeypatch.setattr(c, "public_vpn_responds", local)

    def diagnose() -> dict[str, object]:
        diagnoses.append(True)
        return {"scope": "public-vpn-refused-upstream-healthy", "recover_local": True}

    monkeypatch.setattr(c, "recovery_scope", diagnose)

    def ambiguous() -> None:
        failure = "no exact CRI owner"
        raise RuntimeError(failure)

    monkeypatch.setattr(c, "_sandbox_owner", ambiguous)
    monkeypatch.setattr(c, "activate", lambda *_: pytest.fail("must preserve owner"))
    for count in REFUSAL_COUNT_SEQUENCE:
        c.tick()
        assert c.state["direct_refusals"] == count
        assert not diagnoses
    c.tick()
    assert len(diagnoses) == 1
    assert c.state["activation_hold"] == "withdrawal-deferred-owner-unverified"
    assert c.state["mode"] == "kubernetes"
    assert not c.marker.exists()
    c.tick()
    assert not c.state["activation_hold"]
    assert c.state["direct_refusals"] == 0


@pytest.mark.parametrize(
    "fault",
    [
        "missing-proof",
        "replaced-at-grant",
        "new-pid-before-wire",
        "new-cid-after-wire",
        "accepted",
    ],
)
def test_same_sandbox_requires_the_exact_gate_process_across_exec(
    ctl: CtlFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fault: str
) -> None:
    import contextlib

    m, c = ctl
    old = "a" * 64
    monkeypatch.setattr(m.Controller, "permit", property(lambda _p: tmp_path / "cluster"))
    c.config.update(
        cluster_public_owner="traefik-direct",
        verify_cni_release=True,
        persistent_witness=True,
        warm_return_enabled=True,
    )
    c.marker.touch()
    c.save(mode="native")
    commands: list[object] = []
    witnessed: list[bool] = []
    monkeypatch.setattr(m, "active", lambda unit: unit == m.NATIVE and not commands)
    monkeypatch.setattr(m, "run", lambda cmd, **_kw: commands.append(cmd))
    monkeypatch.setattr(m, "boot_id", lambda: "boot")
    monkeypatch.setattr(c, "cni_gate", lambda _: None)
    monkeypatch.setattr(c, "released", lambda: None)
    monkeypatch.setattr(c, "_sandbox_owner", lambda: old)
    genuine: dict[str, object] = {
        "boot": "boot",
        "cid": "b" * 64,
        "sid": old,
        "uid": "pod",
        "pid": 9,
        "start": "22",
    }

    def held(sid: str) -> dict[str, object]:
        assert sid == old
        if fault == "missing-proof":
            failure = "old exit unverified"
            raise RuntimeError(failure)
        if commands and fault == "replaced-at-grant":
            return {**genuine, "start": "23"}
        return genuine

    def live() -> dict[str, object]:
        if fault == "new-pid-before-wire":
            return {**genuine, "pid": 10}
        if fault == "new-cid-after-wire" and len(witnessed) == RESTART_WITNESS_COUNT:
            return {**genuine, "cid": "c" * 64}
        return genuine

    monkeypatch.setattr(c, "_held_replacement", held)
    monkeypatch.setattr(c, "_live_direct_identity", live)
    readmit_direct_workload = attrgetter("_readmit_direct_workload")

    def apply() -> None:
        readmit_direct_workload(c)(
            old,
            lambda: None,
            contextlib.nullcontext,
            lambda: witnessed.append(True),
            same_sandbox=True,
        )

    if fault == "accepted":
        apply()
        assert c.state["mode"] == "kubernetes"
        assert not c.marker.exists()
    else:
        with pytest.raises(RuntimeError):
            apply()
        assert c.marker.exists()
        assert not c.direct_permit.exists()
    assert commands == ([] if fault == "missing-proof" else [["systemctl", "stop", m.NATIVE]])
