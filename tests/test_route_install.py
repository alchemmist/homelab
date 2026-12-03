import os
import stat

import pytest
import yaml

from services.public_entry.route_install import RouteInstaller


def test_real_compiler_stages_and_withdraws_only_requested_owner(tmp_path):
    writer = RouteInstaller(tmp_path / "private")
    writer.stage(("blog", "monori"))
    target = writer.directory / "routes.yaml"
    original = target.read_bytes()
    writer.stage(("blog",))
    expected = yaml.safe_load(original)
    del expected["http"]["routers"]["monori-frontend"]
    del expected["http"]["services"]["monori-frontend"]
    assert target.read_text() == yaml.safe_dump(expected, sort_keys=True)
    writer.stage(("monori", "blog"))
    assert target.read_bytes() == original
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    for invalid in [(), ("unknown",), ("blog", "blog")]:
        with pytest.raises(ValueError):
            writer.stage(invalid)
    assert target.read_bytes() == original
    with pytest.raises(FileExistsError):
        RouteInstaller(writer.directory)


def test_pre_replace_failure_and_unowned_fragment(tmp_path, monkeypatch):
    writer = RouteInstaller(tmp_path / "private")
    writer.stage(("blog",))
    target = writer.directory / "routes.yaml"
    old = target.read_bytes()

    def fail(*args, **kwargs):
        raise OSError("fixture")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="fixture"):
        writer.stage(("monori",))
    assert list(writer.directory.iterdir()) == [target] and target.read_bytes() == old
    (writer.directory / "foreign.yaml").touch()
    with pytest.raises(ValueError, match="unexpected fragment"):
        writer.stage(("blog",))
    assert target.read_bytes() == old


def test_directory_sync_error_does_not_imply_rollback(tmp_path, monkeypatch):
    writer = RouteInstaller(tmp_path / "private")
    writer.stage(("blog",))
    sync = os.fsync

    def fail_directory(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError("directory sync failed")
        sync(fd)

    monkeypatch.setattr(os, "fsync", fail_directory)
    with pytest.raises(OSError, match="directory sync failed"):
        writer.stage(("monori",))
    (target,) = writer.directory.iterdir()
    assert target.name == "routes.yaml"
    assert set(yaml.safe_load(target.read_bytes())["http"]["routers"]) == {"monori-frontend"}


@pytest.mark.parametrize("phase", ["before-replace", "after-replace"])
def test_process_loss_does_not_authorize_restart_adoption(tmp_path, phase):
    import subprocess
    import sys
    from pathlib import Path

    # Kill the writer at the actual replacement boundary; do not run finally.
    # This is process death on a running filesystem, not machine power loss.
    script = """
import os, sys
from pathlib import Path
from services.public_entry.route_install import RouteInstaller
writer = RouteInstaller(Path(sys.argv[1]))
writer.stage(("blog", "monori"))
replace = os.replace
def stop(src, dst, **kwargs):
    if sys.argv[2] == "after-replace":
        replace(src, dst, **kwargs)
    os._exit(73)
os.replace = stop
writer.stage(("blog",))
"""
    previous = tmp_path / "previous"
    proc = subprocess.run(
        [sys.executable, "-E", "-c", script, str(previous), phase],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        timeout=60,
    )
    assert proc.returncode == 73
    original = {p.name: p.read_bytes() for p in previous.iterdir()}
    target = original["routes.yaml"]
    routers = set(yaml.safe_load(target)["http"]["routers"])
    if phase == "before-replace":
        assert routers == {"blog-www", "monori-frontend"}
        (temporary,) = set(original) - {"routes.yaml"}
        assert temporary.startswith(".candidate-")
    else:
        assert routers == {"blog-www"} and set(original) == {"routes.yaml"}
    with pytest.raises(FileExistsError):
        RouteInstaller(previous)
    fresh = RouteInstaller(tmp_path / "fresh")
    fresh.stage(("blog",))
    rebuilt = (fresh.directory / "routes.yaml").read_bytes()
    assert rebuilt == (original[temporary] if phase == "before-replace" else target)
    assert {p.name: p.read_bytes() for p in previous.iterdir()} == original


def test_relative_directory_is_bound_at_creation(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    writer = RouteInstaller("private")
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    writer.stage(("blog",))
    assert (tmp_path / "private/routes.yaml").is_file() and not list(other.iterdir())


def test_rejected_compiler_reports_only_exit_status(tmp_path, monkeypatch):
    import subprocess

    writer = RouteInstaller(tmp_path / "private")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess([], 2, b"partial", b"private"),
    )
    with pytest.raises(ValueError, match=r"^route compilation rejected \(exit 2\)$"):
        writer.stage(("blog",))
    assert not list(writer.directory.iterdir())


def test_compiler_timeout_preserves_previous_snapshot(tmp_path, monkeypatch):
    import subprocess

    writer = RouteInstaller(tmp_path / "private")
    writer.stage(("blog",))
    target = writer.directory / "routes.yaml"
    old = target.read_bytes()

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired([], 90, output=b"partial", stderr=b"private")

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(TimeoutError, match="timed out before publication"):
        writer.stage(("monori",))
    assert list(writer.directory.iterdir()) == [target] and target.read_bytes() == old


def test_withdraw_pr_agent_from_complete_reviewed_bundle(tmp_path):
    from services.public_entry.route_cli import OWNERS

    writer = RouteInstaller(tmp_path / "complete")
    writer.stage(OWNERS)
    target = writer.directory / "routes.yaml"
    previous = target.read_bytes()
    expected = yaml.safe_load(previous)
    del expected["http"]["routers"]["pr_agent-root"]
    del expected["http"]["services"]["pr_agent-native"]
    writer.stage(tuple(owner for owner in OWNERS if owner != "pr-agent"))
    assert yaml.safe_load(target.read_bytes()) == expected
    writer.stage(OWNERS)
    assert target.read_bytes() == previous
