"""Exercise a detached installation without the repository or Ansible."""

import shutil
import subprocess
import tempfile
import unittest
from os import environ
from pathlib import Path


class StandaloneTests(unittest.TestCase):
    """Detached installation checks that must not depend on the repository."""

    def test_detached_cli(self) -> None:
        """The installed CLI must run its subcommand help without the repo."""
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            src = base / "source"
            shutil.copytree(Path(__file__).resolve().parents[1], src)
            subprocess.run(
                ["make", "install", "DESTDIR=" + str(base / "image")],
                cwd=src,
                check=True,
                stdout=subprocess.DEVNULL,
            )
            shutil.rmtree(src)
            cli = base / "image/usr/local/bin/homelab-watchdog"
            for args in (["--help"], ["server", "--help"], ["relay", "--help"]):
                result = subprocess.run(
                    [cli, *args],
                    cwd=base,
                    env={**environ, "PYTHONPATH": ""},
                    capture_output=True,
                    check=False,
                )
                assert result.returncode == 0, result.stderr

    def test_generic_install_preserves_pinned_release(self) -> None:
        """A stale pinned release must survive a re-run install untouched."""
        with tempfile.TemporaryDirectory() as temp:
            prefix = Path(temp) / "usr/local"
            cli = prefix / "bin/homelab-watchdog"
            cli.parent.mkdir(parents=True)
            target = "../lib/homelab-watchdog-923148527/watchdog"
            cli.symlink_to(target)
            result = subprocess.run(
                ["make", "install", "DESTDIR=" + temp],
                cwd=Path(__file__).resolve().parents[1],
                capture_output=True,
                check=False,
            )
            assert result.returncode != 0, result.stderr
            assert str(cli.readlink()) == target
            assert not (prefix / "lib").exists()
