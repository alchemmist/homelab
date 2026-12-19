"""Exercise preview reconciliation without GitHub, Harbor or Kubernetes access."""

import runpy
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[2] / "deploy/wishlist-beta/config/reconcile.py"
)


@pytest.mark.parametrize("annotation", [None, "b" * 40, "a" * 40])
def test_head_annotation_tracks_even_an_unchanged_image(annotation: str | None) -> None:
    """Patch stale or missing head metadata, but leave a current preview untouched."""
    module = runpy.run_path(str(SCRIPT))
    name = "wishlist-pr-1"
    sha = "a" * 40
    ref = "harbor.example/project/image@sha256:" + "1" * 64
    key = "wishlist.alchemmist.xyz/head-sha"
    metadata = {"name": name, "uid": "service-id"}
    existing = {
        "metadata": {
            **metadata,
            **({"annotations": {key: annotation}} if annotation else {}),
        },
        "spec": {
            "image": ref,
            "port": 8000,
            "postgres": "pg-internal",
            "retention": "delete",
        },
    }
    kube = Mock(return_value={"items": [existing]})
    pull = {
        "number": 1,
        "draft": False,
        "head": {"sha": sha, "repo": {"full_name": module["REPO"]}},
    }
    reconcile = module["reconcile"]
    with patch.dict(
        reconcile.__globals__,
        kube=kube,
        image=Mock(return_value=ref),
        fetch=Mock(return_value=[pull]),
    ):
        reconcile()
    if annotation == sha:
        kube.assert_called_once_with()
    else:
        kube.assert_called_with(
            "/" + name,
            "PATCH",
            {
                "apiVersion": "platform.kosm.io/v1alpha1",
                "kind": "KosmService",
                "metadata": {"name": name, "annotations": {key: sha}},
                "spec": existing["spec"],
            },
        )


@pytest.mark.parametrize(
    ("state", "merged_at", "expected"),
    [
        ("open", None, False),
        ("closed", None, True),
        ("closed", "2026-12-01T10:00:01Z", False),
        ("closed", "2026-12-01T10:00:00Z", True),
    ],
)
def test_cleanup_boundary(state: str, merged_at: str | None, expected: bool) -> None:
    """Only a completed 72-hour merge window or unmerged closure permits deletion."""
    module = runpy.run_path(str(SCRIPT))
    record = {
        "state": state,
        "merged_at": merged_at,
        "base": {"repo": {"full_name": module["REPO"]}},
    }
    assert (
        module["cleanup_due"](record, datetime.fromisoformat("2026-12-04T10:00:00Z"))
        is expected
    )
