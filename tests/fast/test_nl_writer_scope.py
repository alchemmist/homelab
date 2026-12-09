"""Scope projection for the NL admission rehearsal; unrelated data stays out of output."""

import json
import runpy
from pathlib import Path
from typing import cast

import pytest

MODULE = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "tools/rehearsals/nl-writer-scope-audit.py")
)


@pytest.mark.parametrize("container_type", ["containers", "initContainers", "ephemeralContainers"])
@pytest.mark.parametrize(
    ("source", "match"),
    [
        ("/", True),
        ("/srv", True),
        ("/srv/x-ui-lab/db/a", True),
        ("/srv/x-ui-lab/db.old", False),
        ("/elsewhere/../srv", True),
    ],
)
def test_scope_uses_source_not_labels_or_mount_destination(
    container_type: str, source: str, match: bool
) -> None:
    pod = {
        "kind": "Pod",
        "metadata": {"name": "unlabelled", "namespace": "other"},
        "spec": {
            "nodeName": "test",
            "volumes": [{"name": "v", "hostPath": {"path": source}}],
            container_type: [
                {
                    "env": [{"name": "UNRELATED", "value": "not-output"}],
                    "volumeMounts": [{"name": "v", "mountPath": "/other"}],
                }
            ],
        },
    }
    out = MODULE["audit"]([pod])
    assert bool(out["writable_candidates"]) == match
    assert "not-output" not in json.dumps(out)
    spec = cast("dict[str, object]", pod["spec"])
    containers = cast("list[dict[str, object]]", spec[container_type])
    mounts = cast("list[dict[str, object]]", containers[0]["volumeMounts"])
    mounts[0]["readOnly"] = True
    out = MODULE["audit"]([pod])
    assert not out["writable_candidates"]
    assert bool(out["counts"].get("readonly-only")) == match
