"""Deadline and gate contract of the reviewed direct-permit handoff script."""

import json
import os
import runpy
import types
from pathlib import Path

import pytest

root = Path(__file__).resolve().parents[1]
perm = runpy.run_path(str(root / "ansible/scripts/moscow-direct-permits.py"))
api = runpy.run_path(str(root / "ansible/scripts/moscow-direct-rollback.py"))


@pytest.fixture(autouse=True)
def root_owned_fixture_permit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Pin the fixture cluster permit to a root-owned regular file."""

    def lstat(path: Path) -> os.stat_result | types.SimpleNamespace:
        st = os.lstat(path)
        if path == tmp_path / "cluster":
            return types.SimpleNamespace(st_mode=st.st_mode, st_uid=0)
        return st

    monkeypatch.setattr(Path, "lstat", lstat)


def transaction(
    tmp_path: Path,
) -> tuple[types.SimpleNamespace, types.SimpleNamespace, list[str]]:
    """Arm a fresh window with stub relay and controller surfaces."""
    p = tmp_path / "cluster"
    d = tmp_path / "direct"
    p.write_text('{"owner":"kubernetes"}')
    p.chmod(0o600)
    calls: list[str] = []
    r = types.SimpleNamespace(
        atomic=lambda path, v: path.write_text(json.dumps(v)),
        boot_id=lambda: "test-boot",
    )
    c = types.SimpleNamespace(
        permit=p,
        direct_permit=d,
        config={"verify_cni_release": True},
        healthy=lambda: True,
        cni_gate=calls.append,
        released=lambda: calls.append("released-binds-cni"),
        direct_sandbox_absent=lambda _orig: calls.append("no-sandbox"),
        revoke_direct=lambda: d.unlink(missing_ok=True),
    )
    perm["prepare"](c, tmp_path, r, 90)
    return c, r, calls


def test_rollback_requires_release_and_never_reopens_direct(tmp_path: Path) -> None:
    """Rollback reverts to the baseline and never re-admits the direct owner."""
    c, r, calls = transaction(tmp_path)

    def act(s: str) -> None:
        perm["act"](s, c, tmp_path, r)

    with pytest.raises(RuntimeError):
        act("admit-direct")
    act("release-old")
    assert not c.permit.exists()
    act("admit-direct")
    assert c.direct_permit.exists()
    with pytest.raises(RuntimeError):
        act("rollback")
    (tmp_path / "rollback-now").touch()
    act("rollback")
    assert not c.direct_permit.exists()
    assert json.loads(c.permit.read_text()) == {"owner": "kubernetes"}
    assert calls[-2:] == ["no-sandbox", "released-binds-cni"]
    with pytest.raises(RuntimeError):
        act("admit-direct")


@pytest.mark.parametrize("bad", ["bind", "expired", "competing", "reboot"])
def test_failed_gate_does_not_admit_direct(tmp_path: Path, bad: str) -> None:
    """A failed local gate never leaves a direct permit behind."""
    c, r, _ = transaction(tmp_path)
    perm["act"]("release-old", c, tmp_path, r)
    if bad == "bind":

        def fail() -> None:
            reason = "in use"
            raise OSError(reason)

        c.released = fail
    elif bad == "expired":
        (tmp_path / "rollback-now").touch()
    elif bad == "reboot":
        r.boot_id = lambda: "new"
    else:
        c.permit.touch()
    with pytest.raises((OSError, RuntimeError)):
        perm["act"]("admit-direct", c, tmp_path, r)
    assert not c.direct_permit.exists()


def test_armed_noop_rollback_preserves_old(tmp_path: Path) -> None:
    """An armed rollback only reverts the phase and preserves the old permit."""
    c, _r, _calls = transaction(tmp_path)
    (tmp_path / "rollback-now").touch()
    perm["act"]("rollback", c, tmp_path, _r)
    assert c.permit.is_file()
    assert not c.direct_permit.exists()


def test_rollback_refuses_root_reenabled_child(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rollback fences reject a child Deployment with re-enabled automation."""
    g = api["fences"].__globals__
    monkeypatch.setitem(
        g,
        "get",
        lambda *_args: {"spec": {"syncPolicy": {"automated": {}}}, "status": {}},
    )
    with pytest.raises(ValueError, match="child automation or operation active"):
        api["fences"]()
