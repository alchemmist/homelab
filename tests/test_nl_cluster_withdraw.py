"""Replaced or uncommissioned Kubernetes owners cannot close the writer permit."""

import importlib
from pathlib import Path
from unittest.mock import Mock

import pytest


def test_changed_owner_vetoes_permit(monkeypatch):
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[1] / "tools/watchdog/runtime")
    )
    m = importlib.import_module("writer_cluster")
    identity = Mock(side_effect=[("old",), ("new",)])
    monkeypatch.setattr(m, "identity", identity)
    denial = Mock()
    monkeypatch.setattr(m, "require_denial", denial)
    moved = []

    def withdraw(session, pin, check):
        check()
        moved.append(pin)

    monkeypatch.setattr(m, "withdraw", withdraw)
    with pytest.raises(RuntimeError, match="Writer changed"):
        m.close_cluster_admission(object(), "name", "uid", (1, 2), (1, 3))
    assert not moved
    denial.assert_called_once()
