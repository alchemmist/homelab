"""Only a released activation can dispatch return; interrupted stops never replay."""

import importlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize(
    "case",
    ["cooldown", "busy", "accepted", "stop-unknown", "owner-changed", "claim-lost"],
)
def test_timer_return(monkeypatch, tmp_path, case):
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[1] / "tools/watchdog/runtime")
    )
    m = importlib.import_module("writer_timer_return")
    monkeypatch.setattr(m, "require_capacity", Mock())
    j = tmp_path / "live"
    j.mkdir()
    owner = (8756432, "8", 1, 2, 3, 4, 5, 6)
    (j / "coordinator-released").write_text("boot")
    (j / "accepted-owner").write_text(
        json.dumps(
            {"owner": owner, "boot": "boot", "accepted": 10, "retired_uid": "old"}
        )
    )
    (j / "native-recovery-accepted").write_text(
        json.dumps({"phase": "native-recovery-accepted", "uid": "old", "boot": "boot"})
    )
    monkeypatch.setattr(m.time, "monotonic", lambda: 20 if case == "cooldown" else 2000)
    monkeypatch.setattr(
        m,
        "native_identity",
        Mock(return_value=() if case == "owner-changed" else owner),
    )
    monkeypatch.setattr(m, "OWNER", tmp_path)
    w = Mock()
    session = Mock()
    session.poll.return_value = 1 if case == "claim-lost" else None
    w.coordinated_return.side_effect = lambda *, workload_transfer: (
        {"mode": "fallback", "return_deferred": True}
        if case == "busy"
        else workload_transfer(session)
    )
    meta = {"uid": "new", "name": "x-ui-pod"}
    monkeypatch.setattr(
        m,
        "query",
        Mock(
            side_effect=[
                {"items": [{"metadata": meta}]},
                {
                    "metadata": meta,
                    "status": {
                        "containerStatuses": [
                            {"containerID": "containerd://cid", "ready": True}
                        ]
                    },
                },
            ]
        ),
    )
    monkeypatch.setattr(m, "waiter", Mock(return_value=("new", "cid", 3, "4")))
    for key in (
        "native_fenced",
        "require_closed",
        "require_denial",
        "verify",
        "accept",
        "confirm",
    ):
        monkeypatch.setattr(m, key, Mock())
    stop = Mock(
        side_effect=TimeoutError("uncertain stop") if case == "stop-unknown" else None
    )
    monkeypatch.setattr(m.subprocess, "run", stop)
    monkeypatch.setattr(
        m.subprocess,
        "check_output",
        Mock(return_value="ActiveState=inactive\nJob=\nMainPID=0\nRestart=no\n"),
    )
    visible = Mock(side_effect=[False, True])
    monkeypatch.setattr(m, "writer_visible", visible)
    grant = Mock(side_effect=lambda session, pin, verify: verify())
    monkeypatch.setattr(m, "readmit", grant)
    if case == "accepted":
        observations = list(m.query.side_effect)
        m.query.side_effect = [*observations, observations[-1]]
    if case in ("stop-unknown", "owner-changed", "claim-lost"):
        with pytest.raises((TimeoutError, RuntimeError)):
            m.resume(w, j, "boot")
    else:
        m.resume(w, j, "boot")
    if case == "stop-unknown":
        with pytest.raises(RuntimeError, match="inspection"):
            m.resume(w, j, "boot")
    assert stop.call_count == int(case in ("accepted", "stop-unknown"))
    assert grant.call_count == int(case == "accepted")
    assert len(list(tmp_path.glob("completed-*/return-released"))) == int(
        case == "accepted"
    )
