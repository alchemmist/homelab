"""Exercise a detached installation without the repository or Ansible."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class StandaloneTests(unittest.TestCase):
    def test_detached_cli(self):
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
                    env={**os.environ, "PYTHONPATH": ""},
                    capture_output=True,
                )
                assert result.returncode == 0, result.stderr

    def test_generic_install_preserves_pinned_release(self):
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
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(os.readlink(cli), target)
            self.assertFalse((prefix / "lib").exists())
