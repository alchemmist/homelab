"""Tests for RustFS deployment manifests."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Protocol

ExpectedRun = subprocess.CompletedProcess[bytes]


class GitCommand(Protocol):
    """Shape of the git fixture helper bound by the deploy test."""

    def __call__(self, *args: str) -> str: ...


class RunCommand(Protocol):
    """Shape of the deploy-script runner bound by the deploy test."""

    def __call__(self, revision: str) -> ExpectedRun: ...


def exclude_path(root: Path, git: GitCommand) -> Path:
    """Return the fixture tree's local exclude path recorded by git."""
    return root / git("rev-parse", "--git-path", "info/exclude")


class Deploy(unittest.TestCase):
    """Check the RustFS deploy script's safe refusals and anchored paths."""

    def test_safe_refusals_and_anchored_paths(self) -> None:
        """Refuse untracked or off-anchor runs, then anchor exactly once."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script, values, marker, env, git, rev, chart, tracked = self.fixture(root)
            run = self.runner(script, values, env)

            def refuse(revision: str) -> None:
                """Record that a refused run never invokes the helm shim."""
                assert run(revision).returncode != 0
                assert not marker.exists()

            refuse("0" * 40)
            tracked.write_text("enabled: true\n")
            refuse(rev)
            git("checkout", "--", "charts/rustfs/values.yaml")
            templates = chart / "templates"
            templates.mkdir()
            extra = templates / "extra.yaml"
            extra.write_text("kind: Secret\n")
            refuse(rev)
            extra.unlink()
            excl = exclude_path(root, git)
            excl.parent.mkdir(parents=True, exist_ok=True)
            excl.write_text("charts/rustfs/templates/ignored.yaml\n")
            ignored = templates / "ignored.yaml"
            ignored.write_text("kind: Secret\n")
            refuse(rev)
            ignored.unlink()
            assert run(rev).returncode == 0
            expected_marker_lines = 3
            assert len(marker.read_text().splitlines()) == expected_marker_lines

    def fixture(
        self, root: Path
    ) -> "tuple[Path, Path, Path, dict[str, str], GitCommand, str, Path, Path]":
        """Build the git fixture tree, the recorded helm shim and its paths."""
        source = Path(__file__).resolve().parents[3] / "scripts/rustfs/deploy.sh"
        (root / "scripts/rustfs").mkdir(parents=True)
        script = root / "scripts/rustfs/deploy.sh"
        script.write_bytes(source.read_bytes())
        chart = root / "charts/rustfs"
        chart.mkdir(parents=True)
        tracked = chart / "values.yaml"
        tracked.write_text("enabled: false\n")

        def git(*args: str) -> str:
            """Run one git fixture command in the temporary tree."""
            return (
                subprocess.check_output(["git", "-C", str(root), *args], stderr=subprocess.DEVNULL)
                .decode()
                .strip()
            )

        git("init")
        git("add", ".")
        git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-m",
            "fixture",
        )
        rev = git("rev-parse", "HEAD")
        values = root / "private.yaml"
        values.write_text("{}\n")
        binpath = root / "bin"
        binpath.mkdir()
        marker = root / "called"
        helm = binpath / "helm"
        helm.write_text('#!/bin/sh\necho invoked >> "' + str(marker) + '"\n')
        helm.chmod(0o755)
        env = dict(os.environ, PATH=str(binpath) + os.pathsep + os.environ["PATH"])
        return script, values, marker, env, git, rev, chart, tracked

    def runner(self, script: Path, values: Path, env: dict[str, str]) -> RunCommand:
        """Bind one deploy-script invocation for the given fixture paths."""
        env_dispatch = env

        def run(revision: str) -> ExpectedRun:
            """Invoke the deploy script once with the given revision."""
            return subprocess.run(
                ["bash", str(script), "--apply", revision, str(values)],
                cwd="/",
                env=env_dispatch,
                capture_output=True,
                check=False,
            )

        return run
