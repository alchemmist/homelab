"""A partial timer rollout must not run legacy host fencing, even during recovery."""

import importlib
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("role", ["relay", "server"])
@pytest.mark.parametrize("policy", [None, False, "unknown", "workload-only-v1"])
def test_explicit_policy_never_falls_through(monkeypatch, role, policy):
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[1] / "tools/watchdog/runtime")
    )
    module = importlib.import_module(role)
    cls = module.Controller if role == "relay" else module.Watchdog
    c = object.__new__(cls)
    c.config = {"timer_policy": policy, "warm_return_enabled": True}
    c.state = {"mode": "committing"}
    c.activate = Mock(side_effect=AssertionError("legacy activation"))
    with pytest.raises(RuntimeError, match="timer policy|commissioned adapter"):
        c.tick()
    if policy == "workload-only-v1":
        c._voter_tick = Mock(return_value={"mode": "synthetic"})
        c.tick()
        c._voter_tick.assert_called_once_with()
    c.activate.assert_not_called()


@pytest.mark.parametrize(
    "config, explicit",
    [
        ({"timer_policy": "workload-only-v1", "persistent_witness": True}, False),
        ({"timer_policy": "workload-only-v1", "persistent_witness": False}, True),
        ({"persistent_witness": True}, True),
        ({"timer_policy": "workload-only-v1", "persistent_witness": "true"}, True),
    ],
)
def test_coordinator_rejects_mixed_modes_before_ssh(monkeypatch, config, explicit):
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[1] / "tools/watchdog/runtime")
    )
    m = importlib.import_module("server")
    c = m.Watchdog(config)
    popen = Mock(side_effect=AssertionError("unexpected SSH"))
    monkeypatch.setattr(m.subprocess, "Popen", popen)
    transfer = Mock(side_effect=AssertionError("unexpected transfer"))
    with pytest.raises(
        RuntimeError, match="durable coordinator|Legacy return forbidden"
    ):
        c.coordinated_return(workload_transfer=transfer if explicit else None)
    popen.assert_not_called()
    transfer.assert_not_called()
