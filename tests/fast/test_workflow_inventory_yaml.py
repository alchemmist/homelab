"""Check GitHub event names without changing the process-wide YAML parser."""

from pathlib import Path

import pytest
import yaml

from ci.quality.workflow_inventory import workflow_events


def test_plain_on_and_scalar_branches_remain_text(tmp_path: Path) -> None:
    workflow = tmp_path / "release.yml"
    workflow.write_text("on:\n  push:\n    branches: [main, true, 007]\n")
    assert workflow_events(workflow) == {"push": {"branches": ["main", "true", "007"]}}
    assert yaml.safe_load("true") is True


def test_unknown_tag_is_not_constructed(tmp_path: Path) -> None:
    workflow = tmp_path / "invalid.yml"
    workflow.write_text("on: !unregistered workflow_dispatch\n")
    with pytest.raises(yaml.constructor.ConstructorError):
        workflow_events(workflow)
