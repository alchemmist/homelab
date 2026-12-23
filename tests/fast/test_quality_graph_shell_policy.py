"""Generated recovery scripts must satisfy the repository's shell policy."""

import subprocess
from pathlib import Path

import yaml

from ci.quality.check_yaml import inline_comment_lines
from ci.quality.graph import RepositoryGraph

ROOT = Path(__file__).resolve().parents[2]


def test_generated_recovery_shell_passes_strict_shellcheck() -> None:
    """The publisher emitted from trusted graph inputs is executable and lint-clean."""
    generated = RepositoryGraph.open(ROOT).render()
    publisher = next(
        item
        for item in generated.files
        if item.path.name == "quality-graph-publish.yml"
    )
    workflow = yaml.safe_load(publisher.content)
    job = workflow["jobs"]["recover"]
    assert job["permissions"] == {"actions": "write"}
    assert job["needs"] == "command"
    script = job["steps"][0]["run"]
    checked = subprocess.run(
        ["shellcheck", "--norc", "--enable=all", "--shell=bash", "-"],
        input=script,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr


def test_generated_recovery_shell_fails_before_network_without_run_identity() -> None:
    """Missing workflow identity cannot become an unscoped API request."""
    generated = RepositoryGraph.open(ROOT).render()
    publisher = next(
        item
        for item in generated.files
        if item.path.name == "quality-graph-publish.yml"
    )
    script = yaml.safe_load(publisher.content)["jobs"]["recover"]["steps"][0]["run"]
    result = subprocess.run(
        ["/bin/bash", "-c", script],
        env={"PATH": "/nonexistent"},
        text=True,
        capture_output=True,
        timeout=5,
        check=False,
    )
    assert result.returncode != 0
    assert "GITHUB_REPOSITORY" in result.stderr
    assert "command not found" not in result.stderr


def test_recovery_serializes_only_the_same_target_run() -> None:
    """Duplicate commands cannot race recovery or cancel an active recovery job."""
    generated = RepositoryGraph.open(ROOT).render()
    publisher = next(
        item
        for item in generated.files
        if item.path.name == "quality-graph-publish.yml"
    )
    job = yaml.safe_load(publisher.content)["jobs"]["recover"]
    assert job["concurrency"] == {
        "group": "quality-graph-recover-${{ needs.command.outputs.recovery-run }}",
        "cancel-in-progress": False,
    }


def test_approval_permission_comment_is_specific_to_generated_pr_reads() -> None:
    """Keep the permission rationale mandatory and scoped to the generated PR workflow."""

    path = ".github/workflows/quality-graph.yml"
    source = "      pull-requests: read  # Read the PR approval ledger before running this check.\n"
    assert source in (ROOT / path).read_text()
    assert not list(inline_comment_lines(source, path))
    assert list(inline_comment_lines(source.replace(": read", ": write"), path)) == [1]
    assert list(inline_comment_lines(source, "other.yml")) == [1]
