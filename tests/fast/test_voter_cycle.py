"""Pin the distinction between an acknowledged precommit abort and an ambiguous hold."""

import importlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize(
    "fault",
    [
        "unchanged",
        "owner-changed",
        "permit-reappeared",
        "marker-changed",
        "after-mutation",
    ],
)
def test_coordinated_voter_deferral_keeps_ambiguity_fenced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools/watchdog/runtime"))
    v = importlib.import_module("voter_cycle")
    c = Mock()
    monkeypatch.setattr(v.r, "boot_id", lambda: "fixture")
    c.config = {"observe_direct_exit": True}
    c.state = {
        "mode": "native",
        "serving_identity": {"sid": "original"},
        "voter_boot": "fixture",
        "voter_generation": "generation",
        "return_after": 0,
        "native_pid": "42",
    }
    c.marker = tmp_path / "marker"
    c.permit = tmp_path / "cluster"
    c.direct_permit = tmp_path / "direct"
    c.marker.write_text(json.dumps({"generation": "generation", "boot": "fixture"}))
    session = Mock()
    session.poll.return_value = None
    c._coordinated_return.side_effect = lambda cb: cb(session)

    def readmit(*_args: object, **_kwargs: object) -> None:
        if fault == "permit-reappeared":
            c.direct_permit.touch()
        if fault == "marker-changed":
            c.marker.write_text("{}")
        if fault == "after-mutation":
            failure = "postcommit failure"
            raise RuntimeError(failure)
        witness_failure = "fixture"
        raise v.r.PrecommitWitnessUnavailableError(witness_failure)

    c._readmit_direct_workload.side_effect = readmit
    ids = iter(("42", "43" if fault == "owner-changed" else "42"))

    def advance() -> None:
        v.advance(c, Mock(), Mock(), lambda: next(ids))

    if fault == "unchanged":
        advance()
        c.receipt.assert_called_once_with(
            "return-deferred", reason="voter-native-witness-unavailable"
        )
    else:
        with pytest.raises(RuntimeError):
            advance()
        c.receipt.assert_not_called()


@pytest.mark.parametrize(
    "mode",
    [
        "voter-closing-admission",
        "voter-starting-native",
        "voter-stopping-native",
        "voter-direct-admitting",
        "voter-direct-committing",
        "voter-return-needs-inspection",
    ],
)
@pytest.mark.parametrize("reboot", [True, False])
def test_interrupted_transaction_is_not_replayed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    *,
    reboot: bool,
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools/watchdog/runtime"))
    v = importlib.import_module("voter_cycle")
    c = Mock()
    monkeypatch.setattr(v.r, "boot_id", lambda: "new" if reboot else "old")
    run = Mock()
    monkeypatch.setattr(v.r, "run", run)
    c.config = {"observe_direct_exit": True}
    c.state = {
        "mode": mode,
        "serving_identity": {"sid": "original"},
        "voter_boot": "old",
        "voter_generation": "generation",
    }
    c.marker = tmp_path / "marker"
    c.permit = tmp_path / "cluster"
    c.direct_permit = tmp_path / "direct"
    c.marker.write_text(json.dumps({"generation": "generation", "boot": "old"}))
    barrier, auth, pid = Mock(), Mock(), Mock()
    with pytest.raises(RuntimeError, match=r"reboot|interrupted handoff"):
        v.advance(c, barrier, auth, pid)
    for operation in (
        barrier,
        auth,
        pid,
        run,
        c.save,
        c.revoke_direct,
        c._coordinated_return,
    ):
        operation.assert_not_called()
    assert c.marker.is_file()
    assert not c.direct_permit.exists()


@pytest.mark.parametrize(
    ("local", "pids", "ok"),
    [
        ("91.189.82.238:443", "pid=42,fd=7", True),
        ("91.189.82.238:4430", "pid=42,fd=7", False),
        ("191.189.82.238:443", "pid=42,fd=7", False),
        ("91.189.82.238:443", "pid=142,fd=7", False),
        ("91.189.82.238:443", "pid=42,fd=7),(other,pid=8,fd=3", False),
    ],
)
def test_exact_native_socket_owner(
    monkeypatch: pytest.MonkeyPatch,
    local: str,
    pids: str,
    *,
    ok: bool,
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools/watchdog/runtime"))
    v = importlib.import_module("voter_cycle")
    row = f'LISTEN 0 64 {local} 0.0.0.0:* users:(("xray",{pids}))'
    assert v.native_socket_owned([row], 42, "91.189.82.238", 443) is ok
    assert not v.native_socket_owned([row, row], 42, "91.189.82.238", 443)


def test_held_replacement_starts_only_inside_recovery_barrier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The held-owner proof, marker, start and PID confirmation share one barrier."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools/watchdog/runtime"))
    voter = importlib.import_module("voter_cycle")
    controller = Mock()
    controller.config = {"observe_direct_exit": True}
    controller.state = {
        "mode": "voter-waiting-for-held-replacement",
        "serving_identity": {"sid": "held"},
        "voter_boot": "fixture",
        "voter_generation": "generation",
    }
    controller.marker = tmp_path / "marker"
    controller.recovery_scope.return_value = {"recover_local": True}
    trace = Mock()
    trace.attach_mock(controller, "controller")
    monkeypatch.setattr(voter.r, "boot_id", lambda: "fixture")
    trace.active.return_value = False
    for name in ("active", "atomic", "run"):
        monkeypatch.setattr(voter.r, name, getattr(trace, name))

    @contextmanager
    def barrier() -> Iterator[None]:
        trace.enter()
        try:
            yield
        finally:
            trace.leave()

    voter.advance(controller, barrier, trace.authenticate, trace.pid)
    observed = [name for name, _, _ in trace.mock_calls]
    assert observed[observed.index("enter") :] == [
        "enter",
        "controller.recovery_scope",
        "controller._held_replacement",
        "controller.released",
        "active",
        "controller.save",
        "atomic",
        "run",
        "pid",
        "controller.save",
        "leave",
    ]
    (proof,) = [entry for entry in trace.mock_calls if entry[0] == "controller._held_replacement"]
    assert proof.args == ("held",)
    assert not proof.kwargs
    trace.run.assert_called_once_with(["systemctl", "start", voter.r.NATIVE])
    trace.authenticate.assert_not_called()
