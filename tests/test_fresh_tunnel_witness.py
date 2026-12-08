"""A responding port or stale handshake cannot satisfy the tunnel witness."""

import importlib
from pathlib import Path

import pytest


@pytest.mark.parametrize("bad", ["endpoint", "previous", "payload", "stale", None])
def test_fresh_payload(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bad: str | None) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools/watchdog/runtime"))
    m = importlib.import_module("fresh_tunnels")
    monkeypatch.setattr(m, "ROOT", tmp_path)
    monkeypatch.setattr(m, "protected", lambda *_: None)
    (tmp_path / "awg.address").write_text("198.18.11.2/32")
    calls = []

    def run(*args: str) -> str:
        calls.append(args)
        if args[-1] == "endpoints":
            return "pub 91.189.82.238:" + ("32085" if bad == "endpoint" else "32086")
        if args[-1] == "latest-handshakes":
            if sum(c[-1] == "latest-handshakes" for c in calls) == 1:
                return "pub " + ("1" if bad == "previous" else "0")
            return "pub " + ("1" if bad == "stale" else str(int(m.time.time())))
        if "/usr/bin/ping" in args and bad == "payload":
            flurry = "no payload"
            raise RuntimeError(flurry)
        return ""

    monkeypatch.setattr(m, "run", run)
    if bad:
        with pytest.raises(RuntimeError):
            m.peer("awg")
    else:
        m.peer("awg")
    assert calls[-1][1:3] == ("netns", "del")


@pytest.mark.parametrize(
    "bad",
    [
        "endpoint=127.0.0.1:32086",
        "allowed_ip=0.0.0.0/0",
        "public_key=" + "b" * 64,
        "listen_port=443",
    ],
)
def test_userspace_profile_refuses_extra_or_replaced_fields(
    monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools/watchdog/runtime"))
    m = importlib.import_module("fresh_tunnels")
    cfg = (
        "private_key="
        + ("1" * 64)
        + "\nh1=10101\npublic_key="
        + ("2" * 64)
        + "\nendpoint=91.189.82.238:32086\nallowed_ip=1.1.1.1/32"
    )
    assert m.validated_settings(cfg).startswith("set=1\n")
    with pytest.raises(RuntimeError):
        m.validated_settings(cfg + "\n" + bad)
