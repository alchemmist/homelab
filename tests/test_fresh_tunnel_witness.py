"""A responding port or stale handshake cannot satisfy the tunnel witness."""

import importlib
from pathlib import Path

import pytest


@pytest.mark.parametrize("bad", ["endpoint", "previous", "payload", "stale", None])
def test_fresh_payload(monkeypatch, tmp_path, bad):
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[1] / "tools/watchdog/runtime")
    )
    m = importlib.import_module("fresh_tunnels")
    monkeypatch.setattr(m, "ROOT", tmp_path)
    monkeypatch.setattr(m, "protected", lambda *_: None)
    (tmp_path / "awg.address").write_text("198.18.11.2/32")
    calls = []

    def run(*args):
        calls.append(args)
        if args[-1] == "endpoints":
            return "pub 91.189.82.238:" + ("32085" if bad == "endpoint" else "32086")
        if args[-1] == "latest-handshakes":
            if sum(c[-1] == "latest-handshakes" for c in calls) == 1:
                return "pub " + ("1" if bad == "previous" else "0")
            return "pub " + ("1" if bad == "stale" else str(int(m.time.time())))
        if "/usr/bin/ping" in args and bad == "payload":
            raise RuntimeError("no payload")
        return ""

    monkeypatch.setattr(m, "run", run)
    if bad:
        with pytest.raises(RuntimeError):
            m.peer("awg")
    else:
        m.peer("awg")
    assert calls[-1][1:3] == ("netns", "del")
