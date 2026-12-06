"""First grant cannot be authorized by a stale waiting Pod or exhausted budget."""

import importlib
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("bad", [None, "changed", "expired", "native", "exit", "idle"])
def test_first_writer_grant(monkeypatch, bad):
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[1] / "tools/watchdog/runtime")
    )
    m = importlib.import_module("writer_first_grant")
    session = Mock()
    session.poll.return_value = None
    pin = ("new", "cid", 21, "7")
    moved = []

    def move(session, pin, check):
        check()
        moved.append(pin)

    monkeypatch.setattr(m, "readmit", move)
    monkeypatch.setattr(
        m,
        "waiter",
        Mock(side_effect=[pin, ("new", "other", 22, "8") if bad == "changed" else pin]),
    )
    monkeypatch.setattr(m.time, "monotonic", lambda: 11 if bad == "expired" else 1)
    for key, reason in [
        ("native_fenced", "native"),
        ("verify_nl_writer_exit", "exit"),
        ("verify", "idle"),
    ]:
        monkeypatch.setattr(
            m, key, Mock(side_effect=RuntimeError("refused") if bad == reason else None)
        )

    def go():
        m.grant(session, {"uid": "old"}, pin, (1, 2), (1, 3), decision_deadline=10)

    if bad:
        with pytest.raises(RuntimeError):
            go()
        assert not moved
    else:
        go()
        assert moved == [(1, 3)]
