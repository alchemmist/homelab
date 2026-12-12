"""Exercise the explicit CLI, real kernel mutex and coordinator protocol together."""

import fcntl
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("case", ["busy", "accepted", "uncertain"])
def test_first_writer_cli(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case: str,
    capsys: "pytest.CaptureFixture[str]",
) -> None:
    runtime = Path(__file__).resolve().parents[3] / "tools/watchdog/runtime"
    monkeypatch.syspath_prepend(str(runtime))
    s = importlib.import_module("server")
    w = importlib.import_module("writer_once")
    cycle = importlib.import_module("writer_first_cycle")
    state = tmp_path / "state"
    state.mkdir()
    lock = state / "lock"
    lock.touch(mode=0o600)
    base = tmp_path / "receipts"
    base.mkdir()
    src = base / "old"
    src.write_text('{"uid":"fixture","boot":"fixture-boot"}')
    coord = tmp_path / "coord"
    coord.mkdir()
    conf = tmp_path / "config"
    conf.write_text(
        json.dumps(
            {
                "state_dir": str(state),
                "persistent_witness": True,
                "timer_policy": "workload-only-v1",
            }
        )
    )
    monkeypatch.setattr(sys, "argv", ["watchdog", "first-writer-once", "--config", str(conf)])
    monkeypatch.setattr(w.socket, "gethostname", lambda: "socrat-2")
    monkeypatch.setattr(w.os, "geteuid", lambda: 0)
    monkeypatch.setattr(s, "STATE_DIR", str(state))
    orig_lstat = Path.lstat
    orig_fstat = os.fstat

    def root(st: "os.stat_result") -> "os.stat_result":
        """Model root file ownership only; inode, mode, link count and flock stay real."""
        fields = list(st)
        fields[4] = 0
        return os.stat_result(fields)

    monkeypatch.setattr(Path, "lstat", lambda p: root(orig_lstat(p)))
    monkeypatch.setattr(os, "fstat", lambda f: root(orig_fstat(f)))
    monkeypatch.setattr(w, "BASE", base)
    monkeypatch.setattr(w, "SOURCE", src)
    monkeypatch.setattr(w, "JOURNAL", base / "journal")
    monkeypatch.setattr(w, "require_capacity", Mock())
    source = Mock()
    monkeypatch.setattr(w, "commissioned_source", source)
    monkeypatch.setattr(w, "ready", Mock())
    monkeypatch.setattr(w, "native_fenced", Mock())
    monkeypatch.setattr(w, "patch", Mock())
    monkeypatch.setattr(
        subprocess,
        "check_output",
        lambda cmd, **_kw: "ActiveState=inactive\nJob=\n" if cmd[0] == "systemctl" else b"{}",
    )
    popen = subprocess.Popen

    def spawn(
        cmd: "list[str]",
        *,
        stdin: "int | None" = subprocess.PIPE,
        stdout: "int | None" = subprocess.PIPE,
        stderr: "int | None" = subprocess.DEVNULL,
    ) -> "subprocess.Popen[bytes]":
        assert cmd[0] == "ssh"
        assert cmd[-1] == "vpn-transition"
        assert "-oStrictHostKeyChecking=yes" in cmd
        script = (
            f"import sys,pathlib;sys.path.insert(0,{str(runtime)!r});"
            "from coordinator import serve;sys.exit(serve(pathlib.Path("
            f"{str(coord)!r}),'socrat-2',sys.stdin.buffer,sys.stdout.buffer))"
        )
        return popen(
            [sys.executable, "-I", "-c", script], stdin=stdin, stdout=stdout, stderr=stderr
        )

    monkeypatch.setattr(subprocess, "Popen", spawn)

    def transfer(
        session: "subprocess.Popen[bytes]",
        _k: object,
        old: "dict[str, object]",
        _lp: object,
        _pp: object,
        journal: Path,
        _check_source: object,
        gate: "Mock",
    ) -> "dict[str, object]":
        assert (coord / "transition.claim").is_file()
        assert session.poll() is None
        with lock.open("rb") as contender, pytest.raises(BlockingIOError):
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
        gate()
        journal.mkdir()
        if case == "uncertain":
            msg = "uncertain fixture result"
            raise TimeoutError(msg)
        (journal / "native-recovery-accepted").write_text(
            json.dumps({**old, "phase": "native-recovery-accepted"})
        )
        return {"mode": "native", "first_migration_recovered": True}

    monkeypatch.setattr(cycle, "first_cycle", transfer)
    with lock.open("rb") as held:
        if case == "busy":
            fcntl.flock(held, fcntl.LOCK_EX)
        assert s.main() == (0 if case == "accepted" else 1)
    output = json.loads(capsys.readouterr().out)
    assert (coord / "transition.claim").exists() == (case == "uncertain")
    assert (base / "journal").exists() == (case != "busy")
    if case == "busy":
        assert "holds the node mutex" in output["error"]
        source.assert_not_called()
        assert not list(coord.iterdir())
    if case == "uncertain":
        assert s.main() == 1
        assert "Prior commissioning" in capsys.readouterr().out

    assert (base / "journal/coordinator-released").is_file() == (case == "accepted")
