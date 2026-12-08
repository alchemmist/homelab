"""Prove the manifest gate stays findings-neutral once its binaries are pinned.

The offline gate fails closed and names any absent harness binary before it
renders. That preflight must never change what the gate measures: with helm,
kube-linter, kubeconform and git all resolvable the check runs the ordinary
quality path, and the blocking manifest finding count is a fixed reviewed
number rather than something the preflight can inflate or silently deflate.
Running the real module in a subprocess is the only way to observe the whole
pipeline, including the preflight, exactly as the manifests gate does it.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
REQUIRED_BINARIES = ("helm", "kube-linter", "kubeconform", "git")
BASELINE_MANIFEST_FINDINGS = 725


def _pinned_tool_path(tmp_path: Path) -> str | None:
    """Expose a complete pinned toolset ahead of a normal PATH, offline.

    The manifests gate always runs with the repository tool directory first on
    PATH (the Makefile exports it), so a faithful pinned run resolves the
    harness binaries first while leaving the interpreter and other tools
    reachable. Each binary is symlinked rather than copied because macOS
    refuses to exec a copied signed binary whose code signature no longer
    matches its inode, which would SIGKILL the child. Returns the PATH string,
    or None when a required binary is unpinned in this environment.
    """
    tool_dir = tmp_path / "bin"
    tool_dir.mkdir()
    search = f"{ROOT / '.quality-tools' / 'bin'}{os.pathsep}{os.environ['PATH']}"
    resolved: dict[str, str | None] = {
        name: shutil.which(name, path=search) for name in REQUIRED_BINARIES
    }
    if any(value is None for value in resolved.values()):
        return None
    for name, origin in resolved.items():
        assert origin is not None
        (tool_dir / name).symlink_to(origin)
    return f"{tool_dir}{os.pathsep}{os.environ['PATH']}"


def _run_manifest_gate(tool_path: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """Run the real manifest module against an explicit PATH, capturing output."""
    return subprocess.run(
        [sys.executable, "-m", "ci.quality.charts"],
        env={"PATH": tool_path, "HOME": str(tmp_path)},
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_pinned_binaries_do_not_take_the_missing_binary_path(tmp_path: Path) -> None:
    """A complete toolset must render, never short-circuit on the preflight."""
    tool_path = _pinned_tool_path(tmp_path)
    if tool_path is None:
        pytest.skip("a required binary is unpinned in this environment")
    result = _run_manifest_gate(tool_path, tmp_path)
    assert "missing required binary" not in f"{result.stdout}\n{result.stderr}"
    report = json.loads((ROOT / "reports/manifests.json").read_text())
    assert report.get("failureKind") != "command", report.get("failureKind")
    assert "Blocking findings" in {metric["label"] for metric in report["metrics"]}


def test_finding_count_is_unchanged_with_tools_pinned(tmp_path: Path) -> None:
    """The preflight leaves the blocking manifest finding count untouched.

    A clean main carries a fixed reviewed manifest finding count; a change to
    it is a separate, intentional decision, never a side effect of the missing
    binary diagnostic. The assertion fails loudly if the preflight or the fix
    perturbs the measured set while every binary is resolvable.
    """
    tool_path = _pinned_tool_path(tmp_path)
    if tool_path is None:
        pytest.skip("a required binary is unpinned in this environment")
    _run_manifest_gate(tool_path, tmp_path)
    report = json.loads((ROOT / "reports/manifests.json").read_text())
    labels = {metric["label"]: metric["value"] for metric in report["metrics"]}
    blocking = int(labels["Blocking findings"])
    assert blocking == len(report["findings"])
    assert blocking == BASELINE_MANIFEST_FINDINGS
