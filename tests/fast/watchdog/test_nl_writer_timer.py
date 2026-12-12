"""Timer dispatch must never withdraw a writer on incomplete evidence."""

import importlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize(
    "case",
    ["no-release", "interrupted", "healthy", "witness-error", "listeners-present"],
)
def test_timer_never_withdraws_on_incomplete_evidence(
    case: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "tools/watchdog/runtime"))
    m = importlib.import_module("writer_timer")
    monkeypatch.setattr(m, "JOURNAL", tmp_path)
    w = Mock()
    boot = "test"
    monkeypatch.setattr(m, "Path", lambda _: Mock(read_text=lambda: boot))
    p = {
        "boot": boot,
        "source_uid": "old",
        "phase": "workload-accepted",
        "mode": "kubernetes",
    }
    if case != "no-release":
        (tmp_path / "coordinator-released").write_text(json.dumps(p))
        (tmp_path / "workload-accepted").write_text(json.dumps({**p, "uid": "old"}))
    if case == "interrupted":
        (tmp_path / "timer-native-transition").mkdir()
    for key in ("native_fenced", "require_denial", "identity"):
        monkeypatch.setattr(m, key, Mock(return_value=("new", "cid", 3, "4")))
    monkeypatch.setattr(
        m,
        "query",
        Mock(return_value={"items": [{"metadata": {"name": "pod", "uid": "new"}}]}),
    )
    monkeypatch.setattr(
        m.subprocess,
        "run",
        Mock(return_value=Mock(returncode={"healthy": 0, "listeners-present": 1}.get(case, 2))),
    )
    monkeypatch.setattr(
        m, "require_absent_udp", Mock(side_effect=RuntimeError("listeners present"))
    )
    if case == "healthy":
        assert m.tick(w) == {"mode": "kubernetes", "fresh_tunnels_verified": True}
    else:
        with pytest.raises((RuntimeError, FileNotFoundError)):
            m.tick(w)
    w._coordinated_writer.assert_not_called()
