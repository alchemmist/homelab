"""Never enqueue a legacy native command or adopt another transaction's socket."""

import importlib
from pathlib import Path
from unittest.mock import Mock

import pytest


def test_legacy_unit_rejected_before_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "tools/watchdog/runtime"))
    m = importlib.import_module("writer_native_admission")
    s = Mock()
    s.poll.return_value = None
    start = Mock()
    monkeypatch.setattr(m.subprocess, "run", start)
    monkeypatch.setattr(
        m.subprocess,
        "check_output",
        lambda *_a, **_kw: (
            "ActiveState=inactive\nMainPID=0\nJob=\nRestart=no\n"
            "ExecStart={ path=/writer-gate ; argv[]=/writer-gate native ; }\n"
            "BindReadOnlyPaths="
        ),
    )
    monkeypatch.setattr(
        m,
        "verify_nl_writer_exit",
        Mock(side_effect=AssertionError("unexpected retirement scan")),
    )
    with pytest.raises(RuntimeError, match="not commissioned"):
        m.start_retired(s, {}, (1, 2), m.time.monotonic() + 3)
    start.assert_not_called()
