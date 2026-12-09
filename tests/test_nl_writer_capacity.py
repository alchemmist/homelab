"""The NL writer never withdraws below the reviewed memory and disk floor."""

import importlib
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize(
    ("kb", "disk", "ok"), [(367572, 3, False), (524288, 1, False), (524288, 2, True)]
)
def test_withdrawal_reserve(monkeypatch: pytest.MonkeyPatch, kb: int, disk: int, ok: bool) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools/watchdog/runtime"))
    m = importlib.import_module("writer_capacity")
    monkeypatch.setattr(m, "Path", lambda _: Mock(read_text=lambda: f"MemAvailable: {kb} kB"))
    monkeypatch.setattr(m.os, "statvfs", lambda _: Mock(f_bavail=disk, f_frsize=1024**3))
    if ok:
        m.require_capacity()
    else:
        with pytest.raises(RuntimeError, match="reserve"):
            m.require_capacity()
