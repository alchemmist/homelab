"""An inaccessible API or CRI must not become an empty writer inventory."""

import importlib
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

INVENTORY_TIMEOUT_SECONDS = 8


@pytest.mark.parametrize("bad", [1, 2, None])
def test_inventory_requires_both_sources(
    monkeypatch: pytest.MonkeyPatch, bad: "int | None"
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools/watchdog/runtime"))
    mod = importlib.import_module("writer_retirement")
    calls = []

    def run(
        argv: "list[str]",
        *,
        timeout: int,
        capture_output: bool = False,
        check: bool = False,
    ) -> "subprocess.CompletedProcess[bytes]":
        calls.append(argv)
        assert 0 < timeout <= INVENTORY_TIMEOUT_SECONDS
        assert capture_output is True
        assert check is False
        return subprocess.CompletedProcess(
            argv,
            int(len(calls) == bad),
            stdout=(b'{"kind":"PodList","items":[]}' if len(calls) == 1 else b'{"containers":[]}'),
        )

    with patch.object(subprocess, "run", run):
        if bad:
            with pytest.raises(RuntimeError, match="inventory"):
                mod.local_inventory("/api", "/cri")
            assert len(calls) == bad
        else:
            pods, cri = mod.local_inventory("/api", "/cri")
            assert pods["items"] == []
            assert cri["containers"] == []
            assert calls[0][-2:] == ["--raw", "/api/v1/pods"]
            assert "--config=/cri" in calls[1]
