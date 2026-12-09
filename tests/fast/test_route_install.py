"""Route compilation stages must publish atomically and respect the previous snapshot."""

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from services.public_entry.route_install import RouteInstaller

PUBLISHED_FILE_MODE = 0o600
TERMINAL_EXIT_STATUS = 73
FORBIDDEN_SECTION = "http"


def test_real_compiler_stages_and_withdraws_only_requested_owner(tmp_path: Path) -> None:
    writer = RouteInstaller(tmp_path / "private")
    writer.stage(("blog", "monori"))
    target = writer.directory / "routes.yaml"
    original = target.read_bytes()
    writer.stage(("blog",))
    expected = yaml.safe_load(original)
    del expected[FORBIDDEN_SECTION]["routers"]["monori-frontend"]
    del expected[FORBIDDEN_SECTION]["services"]["monori-frontend"]
    assert target.read_text() == yaml.safe_dump(expected, sort_keys=True)
    writer.stage(("monori", "blog"))
    assert target.read_bytes() == original
    assert stat.S_IMODE(target.stat().st_mode) == PUBLISHED_FILE_MODE
    for invalid in [(), ("unknown",), ("blog", "blog")]:
        with pytest.raises(ValueError, match="explicit distinct reviewed owners"):
            writer.stage(invalid)
    assert target.read_bytes() == original
    with pytest.raises(FileExistsError):
        RouteInstaller(writer.directory)


def test_pre_replace_failure_and_unowned_fragment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = RouteInstaller(tmp_path / "private")
    writer.stage(("blog",))
    target = writer.directory / "routes.yaml"
    old = target.read_bytes()

    def fail(*_args: object, **_kwargs: object) -> None:
        reason = "fixture"
        raise OSError(reason)

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="fixture"):
        writer.stage(("monori",))
    assert list(writer.directory.iterdir()) == [target]
    assert target.read_bytes() == old
    (writer.directory / "foreign.yaml").touch()
    with pytest.raises(ValueError, match="unexpected fragment"):
        writer.stage(("blog",))
    assert target.read_bytes() == old


def test_directory_sync_error_does_not_imply_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = RouteInstaller(tmp_path / "private")
    writer.stage(("blog",))
    sync = os.fsync

    def fail_directory(fd: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            reason = "directory sync failed"
            raise OSError(reason)
        sync(fd)

    monkeypatch.setattr(os, "fsync", fail_directory)
    with pytest.raises(OSError, match="directory sync failed"):
        writer.stage(("monori",))
    (target,) = writer.directory.iterdir()
    assert target.name == "routes.yaml"
    assert set(yaml.safe_load(target.read_bytes())["http"]["routers"]) == {"monori-frontend"}


@pytest.mark.parametrize("phase", ["before-replace", "after-replace"])
def test_process_loss_does_not_authorize_restart_adoption(tmp_path: Path, phase: str) -> None:
    """Kill the writer at the actual replacement boundary, without running finally.

    This is process death on a running filesystem, not
    machine power loss.
    """
    script = f"""
import os, sys
from pathlib import Path
from services.public_entry.route_install import RouteInstaller
writer = RouteInstaller(Path(sys.argv[1]))
writer.stage(("blog", "monori"))
replace = os.replace
def stop(src, dst, **kwargs):
    if sys.argv[2] == "after-replace":
        replace(src, dst, **kwargs)
    os._exit({TERMINAL_EXIT_STATUS})
os.replace = stop
writer.stage(("blog",))
"""
    previous = tmp_path / "previous"
    proc = subprocess.run(
        [sys.executable, "-E", "-c", script, str(previous), phase],
        cwd=Path(__file__).resolve().parents[2],
        check=False,
        timeout=60,
    )
    assert proc.returncode == TERMINAL_EXIT_STATUS
    original = {p.name: p.read_bytes() for p in previous.iterdir()}
    target = original["routes.yaml"]
    routers = set(yaml.safe_load(target)["http"]["routers"])
    temporary: str
    if phase == "before-replace":
        assert routers == {"blog-www", "monori-frontend"}
        (temporary,) = set(original) - {"routes.yaml"}
        assert temporary.startswith(".candidate-")
    else:
        assert routers == {"blog-www"}
        assert set(original) == {"routes.yaml"}
    with pytest.raises(FileExistsError):
        RouteInstaller(previous)
    fresh = RouteInstaller(tmp_path / "fresh")
    fresh.stage(("blog",))
    rebuilt = (fresh.directory / "routes.yaml").read_bytes()
    assert rebuilt == (original[temporary] if phase == "before-replace" else target)
    assert {p.name: p.read_bytes() for p in previous.iterdir()} == original


def test_relative_directory_is_bound_at_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    writer = RouteInstaller("private")
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    writer.stage(("blog",))
    assert (tmp_path / "private/routes.yaml").is_file()
    assert not list(other.iterdir())


def test_rejected_compiler_reports_only_exit_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def rejected_run(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess([], 2, b"partial", b"private")

    writer = RouteInstaller(tmp_path / "private")
    monkeypatch.setattr(subprocess, "run", rejected_run)
    with pytest.raises(ValueError, match=r"^route compilation rejected \(exit 2\)$"):
        writer.stage(("blog",))
    assert not list(writer.directory.iterdir())


def test_compiler_timeout_preserves_previous_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = RouteInstaller(tmp_path / "private")
    writer.stage(("blog",))
    target = writer.directory / "routes.yaml"
    old = target.read_bytes()

    def timeout(*_args: object, **_kwargs: object) -> None:
        raise subprocess.TimeoutExpired([], 90, output=b"partial", stderr=b"private")

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(TimeoutError, match="timed out before publication"):
        writer.stage(("monori",))
    assert list(writer.directory.iterdir()) == [target]
    assert target.read_bytes() == old


def test_withdraw_pr_agent_from_complete_reviewed_bundle(tmp_path: Path) -> None:
    from services.public_entry.route_cli import OWNERS

    writer = RouteInstaller(tmp_path / "complete")
    writer.stage(OWNERS)
    target = writer.directory / "routes.yaml"
    previous = target.read_bytes()
    expected = yaml.safe_load(previous)
    del expected[FORBIDDEN_SECTION]["routers"]["pr_agent-root"]
    del expected[FORBIDDEN_SECTION]["services"]["pr_agent-native"]
    writer.stage(tuple(owner for owner in OWNERS if owner != "pr-agent"))
    assert yaml.safe_load(target.read_bytes()) == expected
    writer.stage(OWNERS)
    assert target.read_bytes() == previous
