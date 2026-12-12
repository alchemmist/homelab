"""A reachable listener or missing evidence must preserve the serving writer."""

import importlib
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("bad", ["one-present", "census-error", "claim-lost", "deadline"])
def test_postgrant_no_mutation_on_ambiguous_fault(
    monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "tools/watchdog/runtime"))
    m = importlib.import_module("writer_postgrant")
    move = Mock()
    monkeypatch.setattr(m, "withdraw", move)
    monkeypatch.setattr(m, "native_fenced", Mock())
    monkeypatch.setattr(m, "require_denial", Mock())
    s = Mock()
    s.poll.return_value = 1 if bad == "claim-lost" else None
    monkeypatch.setattr(m.time, "monotonic", lambda: 10 if bad == "deadline" else 1)
    monkeypatch.setattr(
        m.subprocess,
        "check_output",
        Mock(
            side_effect=[
                "",
                RuntimeError("ss failed") if bad == "census-error" else "UNCONN",
            ]
        ),
    )
    with pytest.raises(RuntimeError):
        m.recover(s, [], "pod", ("uid", "cid", 21, "7"), (1, 2), (1, 3), Mock(), 10)
    move.assert_not_called()
