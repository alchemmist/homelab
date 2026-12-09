"""First grant cannot be authorized by a stale waiting Pod or exhausted budget."""

import importlib
from pathlib import Path
from unittest.mock import Mock

import pytest

WIRE_TIMEOUT_SECONDS = 8


@pytest.mark.parametrize("bad", [None, "changed", "expired", "native", "exit", "idle"])
def test_first_writer_grant(monkeypatch: pytest.MonkeyPatch, bad: str | None) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools/watchdog/runtime"))
    m = importlib.import_module("writer_first_grant")
    session = Mock()
    session.poll.return_value = None
    pin = ("new", "cid", 21, "7")
    moved: list[object] = []

    def move(_session: object, pin: object, check: Mock) -> None:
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

    def go() -> None:
        m.grant(session, {"uid": "old"}, pin, (1, 2), (1, 3), decision_deadline=10)

    if bad:
        with pytest.raises(RuntimeError):
            go()
        assert not moved
    else:
        go()
        assert moved == [(1, 3)]


@pytest.mark.parametrize(
    "bad", [None, "different-waiter", "different-db", "timeout", "lost", "wire"]
)
def test_first_accept_requires_same_waiter_across_witness(
    monkeypatch: pytest.MonkeyPatch, bad: str | None
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools/watchdog/runtime"))
    m = importlib.import_module("writer_first_grant")
    cluster = importlib.import_module("writer_cluster")
    session = Mock()
    session.poll.side_effect = [None, 1 if bad == "lost" else None, None]
    waiter = ("uid", "cid", 21, "7")
    before = (*waiter, 2049, 10)
    after = (*waiter, 2049, 11) if bad == "different-db" else before
    idfn = Mock(
        side_effect=[
            ("other", *before[1:]) if bad == "different-waiter" else before,
            after,
        ]
    )
    monkeypatch.setattr(cluster, "identity", idfn)
    monkeypatch.setattr(m, "native_fenced", Mock())
    wire = Mock(side_effect=RuntimeError("wire") if bad == "wire" else None)
    monkeypatch.setattr(m.subprocess, "run", wire)
    monkeypatch.setattr(
        m.time, "monotonic", Mock(side_effect=[1, 2, 11 if bad == "timeout" else 3, 4])
    )

    def go() -> object:
        return m.accept(session, "pod", waiter, (1, 2), decision_deadline=10)

    if bad:
        with pytest.raises(RuntimeError):
            go()
    else:
        assert go() == before
        assert wire.call_args.kwargs["timeout"] == WIRE_TIMEOUT_SECONDS
    assert wire.call_count == (0 if bad == "different-waiter" else 1)


@pytest.mark.parametrize(("native_return", "expected"), [(False, False), (True, True)])
def test_host_network_ready_cannot_skip_waiter_inspection(
    monkeypatch: pytest.MonkeyPatch, native_return: bool, expected: bool
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools/watchdog/runtime"))
    m = importlib.import_module("writer_first_grant")
    pod = {"status": {"containerStatuses": [{"ready": True}]}}
    cr = {"info": {"pid": 0}, "status": {}}
    monkeypatch.setattr(m, "query", Mock(side_effect=[{"items": [pod]}, cr]))
    container = Mock(return_value="cid")
    monkeypatch.setattr(m, "container", container)
    with pytest.raises(RuntimeError, match="No matching waiting writer"):
        m.waiter("uid", native_return=native_return)
    container.assert_called_once_with(pod, "uid", ready=expected)


def test_pinned_shell_uses_container_absolute_target(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools/watchdog/runtime"))
    m = importlib.import_module("writer_first_grant")
    root = tmp_path / "root"
    b = root / "bin"
    b.mkdir(parents=True)
    bb = b / "busybox"
    bb.touch()
    sh = b / "sh"
    sh.symlink_to("/bin/busybox")
    exe = tmp_path / "exe"
    exe.hardlink_to(bb)
    assert m.pinned_shell(tmp_path, root)
    exe.unlink()
    exe.touch()
    assert not m.pinned_shell(tmp_path, root)
    bb.unlink()
    bb.symlink_to(exe)
    assert not m.pinned_shell(tmp_path, root)
