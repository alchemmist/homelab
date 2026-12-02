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
    assert set(yaml.safe_load(target.read_bytes())["http"]["routers"]) == {
        "monori-frontend"
    }
