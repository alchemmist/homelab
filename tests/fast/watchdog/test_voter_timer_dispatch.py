"""A partial timer rollout must not run legacy host fencing, even during recovery."""

import importlib
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("role", ["relay", "server"])
@pytest.mark.parametrize("policy", [None, False, "unknown", "workload-only-v1"])
def test_explicit_policy_never_falls_through(
    monkeypatch: pytest.MonkeyPatch, role: str, policy: "str | bool | None"
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "tools/watchdog/runtime"))
    module = importlib.import_module(role)
    cls = module.Controller if role == "relay" else module.Watchdog
    c = object.__new__(cls)
    c.config = {"timer_policy": policy, "warm_return_enabled": True}
    c.state = {"mode": "committing"}
    c.activate = Mock(side_effect=AssertionError("legacy activation"))
    with pytest.raises(RuntimeError, match=r"timer policy|commissioned adapter"):
        c.tick()
    if policy == "workload-only-v1":
        c._voter_tick = Mock(return_value={"mode": "synthetic"})
        c.tick()
        c._voter_tick.assert_called_once_with()
    c.activate.assert_not_called()


@pytest.mark.parametrize(
    ("config", "explicit"),
    [
        ({"timer_policy": "workload-only-v1", "persistent_witness": True}, False),
        ({"timer_policy": "workload-only-v1", "persistent_witness": False}, True),
        ({"persistent_witness": True}, True),
        ({"timer_policy": "workload-only-v1", "persistent_witness": "true"}, True),
    ],
)
def test_coordinator_rejects_mixed_modes_before_ssh(
    monkeypatch: pytest.MonkeyPatch, config: "dict[str, object]", explicit: bool
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "tools/watchdog/runtime"))
    m = importlib.import_module("server")
    c = m.Watchdog(config)
    popen = Mock(side_effect=AssertionError("unexpected SSH"))
    monkeypatch.setattr(m.subprocess, "Popen", popen)
    transfer = Mock(side_effect=AssertionError("unexpected transfer"))
    with pytest.raises(RuntimeError, match=r"durable coordinator|Legacy return forbidden"):
        c.coordinated_return(workload_transfer=transfer if explicit else None)
    popen.assert_not_called()
    transfer.assert_not_called()


def test_relay_requires_distinct_lifetime_lock_and_tunnel_witness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "tools/watchdog/runtime"))
    relay = importlib.import_module("relay")
    cycle = importlib.import_module("voter_cycle")
    c = object.__new__(relay.Controller)
    policy = {"device": 3, "inode": 4, "owner_device": 3, "owner_inode": 4, "sha256": "a" * 64}
    c.config = {
        "timer_policy": "workload-only-v1",
        "voter_adapter": "locked-relay-v1",
        "direct_voter_gate": policy,
        "cluster_public_owner": "traefik-direct",
        "verify_cni_release": True,
        "persistent_witness": True,
        "warm_return_enabled": True,
        "observe_direct_exit": True,
    }
    advance = Mock()
    monkeypatch.setattr(cycle, "advance", advance)
    with pytest.raises(RuntimeError, match="commissioned adapter"):
        c.tick()
    policy["owner_inode"] = 7
    monkeypatch.setattr(relay.os, "access", lambda *_: False)
    with pytest.raises(RuntimeError, match="witness not installed"):
        c.tick()
    advance.assert_not_called()
    monkeypatch.setattr(relay.os, "access", lambda *_: True)
    c.tick()
    advance.assert_called_once()
    witness = advance.call_args.args[2]
    run = Mock(side_effect=RuntimeError("unreachable"))
    monkeypatch.setattr(relay, "run", run)
    with pytest.raises(RuntimeError, match="unreachable"):
        witness()
    run.assert_called_once_with(["/usr/local/sbin/homelab-vpn-fresh-tunnels"], timeout=15)


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ({"mode": "fallback", "return_deferred": True}, False),
        ({"mode": "native", "writer_verified": True}, False),
        (
            {"mode": "native", "writer_verified": True, "fresh_tunnels_verified": 1},
            False,
        ),
        (
            {"mode": "native", "writer_verified": True, "fresh_tunnels_verified": True},
            True,
        ),
    ],
)
def test_activation_does_not_release_on_handback_or_partial_evidence(
    monkeypatch: pytest.MonkeyPatch, reply: "dict[str, object]", expected: bool
) -> None:
    import io
    from unittest.mock import MagicMock

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "tools/watchdog/runtime"))
    m = importlib.import_module("server")
    w = m.Watchdog({"timer_policy": "workload-only-v1", "persistent_witness": True})
    w.config.update(writer_lock_device=3, writer_lock_inode=7)
    monkeypatch.setattr(m.os, "access", lambda *_: True)
    confirm = Mock()
    monkeypatch.setattr(importlib.import_module("writer_acceptance"), "confirm", confirm)
    lock = MagicMock()
    lock.stdout = io.BytesIO(b"LOCKED\nRELEASED\n")
    lock.poll.return_value = None
    lock.wait.return_value = 0
    child = MagicMock()
    child.__enter__.return_value = lock
    monkeypatch.setattr(m.subprocess, "Popen", lambda *_args, **_kwargs: child)
    monkeypatch.setattr(m.select, "select", lambda *_args: ([lock.stdout], [], []))
    if expected:
        assert w.coordinated_activation(lambda _session: reply) == reply
        confirm.assert_called_once_with(lock, 3, 7)
        lock.stdin.write.assert_called_once_with(b"COMMIT\n")
    else:
        with pytest.raises(RuntimeError, match="retaining coordinator claim"):
            w.coordinated_activation(lambda _session: reply)
        lock.stdin.write.assert_not_called()
