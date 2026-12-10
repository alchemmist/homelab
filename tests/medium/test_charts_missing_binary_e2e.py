"""Compare the CLI preflight with the underlying manifest checker on the same checkout."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_manifest_preflight_preserves_full_report(tmp_path: Path) -> None:
    """Both paths must write fresh, identical reports, not a fixed historical debt count."""
    search = os.pathsep.join((str(ROOT / ".quality-tools/bin"), os.environ.get("PATH", os.defpath)))
    if not all(
        shutil.which(tool, path=search) for tool in ("helm", "kube-linter", "kubeconform", "git")
    ):
        pytest.skip("manifest tools unavailable")
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "clone", "--quiet", "--local", str(ROOT), str(checkout)], check=True)
    changes = subprocess.check_output(
        ["git", "diff", "--binary", "--no-ext-diff", "HEAD", "--"], cwd=ROOT
    )
    if changes:
        subprocess.run(
            ["git", "apply", "--index", "--binary", "-"], cwd=checkout, input=changes, check=True
        )
    env = {"PATH": search, "HOME": str(tmp_path)}
    reference = tmp_path / "reference.json"
    direct = subprocess.run(
        [
            sys.executable,
            "-c",
            "from ci.quality import charts; from pathlib import Path; import sys; "
            "findings, count, _ = charts.check(); "
            "sys.exit(charts.report('manifests', findings, count, Path(sys.argv[1])))",
            str(reference),
        ],
        cwd=checkout,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    expected = json.loads(reference.read_text())
    assert "findings" in expected
    assert expected.get("failureKind") != "command"
    assert direct.returncode == int(bool(expected["findings"])), direct.stderr
    actual = checkout / "reports/manifests.json"
    assert not actual.exists()
    result = subprocess.run(
        [sys.executable, "-m", "ci.quality.charts"],
        cwd=checkout,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == direct.returncode, result.stderr
    assert json.loads(actual.read_text()) == expected
