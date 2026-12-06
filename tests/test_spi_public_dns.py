"""Offline exact SPI-only DNS addition across all ingress health combinations."""

import importlib.util
import re
import unittest
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]

PUBLIC_FILE_MODE = 0o755


def load(path: Path, name: str) -> ModuleType:
    """Import one named module from a file path for isolated testing."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SPIOnlyDNSTests(unittest.TestCase):
    """Ensure DNS zone changes stay SPI-only across health states."""

    def test_only_spi_changes_for_all_four_health_states(self) -> None:
        new = load(ROOT / "ansible/scripts/public_dns_zone.py", "spi_zone")
        old = load(ROOT / "ansible/scripts/public_dns_zone.py", "previous_zone")
        old.FAILOVER.remove("spi.socrat")
        guard = load(ROOT / "ansible/scripts/spi-public-dns.py", "spi_guard")
        guard.delta(old, new)
        for home, vps in ((True, True), (True, False), (False, True), (False, False)):
            with self.subTest(home=home, vps=vps):
                before = old.render(serial=123, home_up=home, vps_up=vps).splitlines()
                after = new.render(serial=123, home_up=home, vps_up=vps).splitlines()
                assert [r for r in after if not r.startswith("spi.socrat IN A ")] == before
                assert [r for r in after if r.startswith("spi.socrat IN A ")] == [
                    "spi.socrat IN A " + a for a in old.healthy_addresses(home_up=home, vps_up=vps)
                ]
                assert "*.socrat" not in "\n".join(after)
        vars(new)["TTL"] = int(new.TTL) + 1
        with pytest.raises(RuntimeError, match="Unrelated DNS record change"):
            guard.delta(old, new)


class DNSPreflightSafetyTests(unittest.TestCase):
    """Verify preflight rejects directories and symlinked inputs."""

    def test_loader_rejects_directories_and_symlinks(self) -> None:
        import tempfile

        guard = load(ROOT / "ansible/scripts/spi-public-dns.py", "safe_loader")
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            renderer = base / "renderer.py"
            renderer.write_text("VALUE = 1\n")
            link = base / "linked.py"
            link.symlink_to(renderer)
            for path in (base, link):
                with (
                    self.subTest(path=path.name),
                    pytest.raises(RuntimeError, match="Unsafe renderer"),
                ):
                    guard.load(path, "invalid")

    def test_malformed_renderer_has_controlled_error(self) -> None:
        import tempfile

        guard = load(ROOT / "ansible/scripts/spi-public-dns.py", "syntax_guard")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "proposed.py"
            for content in ("def broken(:", 'raise ValueError("private diagnostic")'):
                path.write_text(content)
                with (
                    self.subTest(content=content),
                    pytest.raises(
                        RuntimeError,
                        match=re.escape("Invalid DNS renderer: proposed.py"),
                    ),
                ):
                    guard.load(path, "malformed")

    def test_uncertain_marker_is_checked_after_lock_acquisition(self) -> None:
        import tempfile
        from unittest.mock import Mock, patch

        guard = load(ROOT / "ansible/scripts/spi-public-dns.py", "lock_guard")
        require = guard.require
        previous_umask = guard.os.umask(0o077)
        self.addCleanup(guard.os.umask, previous_umask)

        def fixture_permissions(ok: object, message: str) -> None:
            # Fixture files are user-owned; retain every non-ownership safety check.
            if message not in ("Unsafe renderer", "Unsafe state directory"):
                require(ok, message)

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            current = base / "current.py"
            current.write_text("VALUE = 1\n")
            (base / "proposed.py").write_text("VALUE = 2\n")

            def acquired(_fd: int, operation: object) -> None:
                assert operation == guard.fcntl.LOCK_EX
                # Simulate a prior writer leaving an uncertain marker before releasing its lock.
                (base / "uncertain.json").write_text("{}")

            loader = Mock()
            with (
                patch.object(guard, "CURRENT", current),
                patch.object(guard, "ROOT", base),
                patch.object(guard, "require", side_effect=fixture_permissions),
                patch.object(guard.fcntl, "flock", side_effect=acquired),
                patch.object(guard, "load", loader),
                patch("sys.argv", ["spi-public-dns"]),
                pytest.raises(RuntimeError, match="Uncertain prior write"),
            ):
                guard.main()
            loader.assert_not_called()
            assert not (base / "before.py").exists()
            assert current.read_text() == "VALUE = 1\n"

    def test_missing_state_directory_has_controlled_stop(self) -> None:
        import tempfile
        from unittest.mock import patch

        guard = load(ROOT / "ansible/scripts/spi-public-dns.py", "missing_state_guard")
        previous = guard.os.umask(0o077)
        self.addCleanup(guard.os.umask, previous)
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing"
            with (
                patch.object(guard, "ROOT", missing),
                patch("sys.argv", ["spi-public-dns"]),
                pytest.raises(RuntimeError, match="Unsafe state directory"),
            ):
                guard.main()
            assert not missing.exists()


class ExclusiveRendererTests(unittest.TestCase):
    """Check the renderer never overwrites an existing regular file."""

    def test_existing_regular_file_is_not_overwritten(self) -> None:
        import tempfile

        guard = load(ROOT / "ansible/scripts/spi-public-dns.py", "exclusive_file_guard")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "stage.tmp"
            path.write_bytes(b"original")
            with pytest.raises(RuntimeError, match="Unexpected temporary renderer"):
                guard.stage_renderer(path, b"replacement")
            assert path.read_bytes() == b"original"

    def test_existing_and_dangling_symlinks_are_not_followed(self) -> None:
        import tempfile

        guard = load(ROOT / "ansible/scripts/spi-public-dns.py", "exclusive_link_guard")
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            for existing in (True, False):
                target = base / ("existing" if existing else "absent")
                if existing:
                    target.write_bytes(b"original")
                link = base / ("live.tmp" if existing else "dangling.tmp")
                link.symlink_to(target)
                with (
                    self.subTest(existing=existing),
                    pytest.raises(RuntimeError, match="Unexpected temporary renderer"),
                ):
                    guard.stage_renderer(link, b"replacement")
                assert link.is_symlink()
                if existing:
                    assert target.read_bytes() == b"original"
                else:
                    assert not target.exists()

    def test_new_inode_has_expected_public_renderer_mode_and_contents(self) -> None:
        import stat
        import tempfile

        guard = load(ROOT / "ansible/scripts/spi-public-dns.py", "new_inode_guard")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "stage.tmp"
            guard.stage_renderer(path, b"VALUE = 1\n")
            assert path.read_bytes() == b"VALUE = 1\n"
            assert stat.S_IMODE(path.stat().st_mode) == PUBLIC_FILE_MODE
