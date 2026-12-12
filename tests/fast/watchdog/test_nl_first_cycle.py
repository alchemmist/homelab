"""Do not start a second commissioning operation after an uncertain API result."""

import importlib
from pathlib import Path
from unittest.mock import Mock

import pytest


def test_first_cycle_never_replays(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "tools/watchdog/runtime"))
    m = importlib.import_module("writer_first_cycle")
    session = Mock()
    session.poll.return_value = None
    monkeypatch.setattr(m, "native_fenced", Mock())
    submit = Mock(side_effect=TimeoutError("ambiguous API write"))
    monkeypatch.setattr(m, "submit", submit)
    journal = tmp_path / "transaction"
    args: tuple[object, ...] = (
        session,
        [],
        {"boot": "fixture", "uid": "old"},
        (1, 2),
        (1, 3),
        journal,
        Mock(),
        Mock(),
    )
    with pytest.raises(TimeoutError):
        m.first_cycle(*args)
    assert (journal / "submitting-fence").is_file()
    with pytest.raises(FileExistsError):
        m.first_cycle(*args)
    submit.assert_called_once()


def test_first_recovery_refuses_attempted_grant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "tools/watchdog/runtime"))
    m = importlib.import_module("writer_first_cycle")
    native = Mock()
    monkeypatch.setattr(importlib.import_module("writer_native_admission"), "start_retired", native)
    for phase in (
        "submitting-fence",
        "submitting-replace",
        "replace-submitted",
        "granting-once",
        "recovering-before-grant",
    ):
        (tmp_path / phase).touch()
    with pytest.raises(RuntimeError, match="Ambiguous"):
        m.recover_before_grant(Mock(), {}, (1, 2), (1, 3), tmp_path, 100)
    native.assert_not_called()
