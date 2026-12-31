"""Exercise preview reconciliation without GitHub, Harbor or Kubernetes access."""

import runpy
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy/wishlist-beta/config/reconcile.py"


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
    assert module["cleanup_due"](record, datetime.fromisoformat("2026-12-04T10:00:00Z")) is expected


@pytest.mark.parametrize("project", ["wishlist", "monori"])
def test_bulk_retention_only_defers_individual_checks(project: str) -> None:
    """Verify every potential deletion directly, including items outside the closed page."""
    module = runpy.run_path(str(SCRIPT.parents[2] / f"{project}-beta/config/reconcile.py"))
    reconcile = module["reconcile"]
    items = [{"metadata": {"name": f"{project}-pr-{i}", "uid": str(i)}} for i in range(1, 4)]
    base = {"repo": {"full_name": module["REPO"]}}
    closed = {"base": base, "state": "closed", "merged_at": None}
    recent = [{**closed, "number": 1, "merged_at": "2099-01-01T00:00:00Z"}, {**closed, "number": 2}]
    replies = [recent] if project == "wishlist" else [{"state": "open"}]
    fetch = Mock(side_effect=[[], *replies, {"state": "open"}, {"state": "open"}])
    kube = Mock(return_value={"items": items})
    token_file = Mock()
    token_file.is_file.return_value = True
    token_file.read_text.return_value = "synthetic-token"
    with patch.dict(reconcile.__globals__, kube=kube, fetch=fetch, GITHUB_TOKEN_FILE=token_file):
        reconcile()
    kube.assert_called_once_with()
    if project == "monori":
        assert [call.args[0].split("/")[-1] for call in fetch.call_args_list[1:]] == ["1", "2", "3"]
        return
    assert "state=closed" in fetch.call_args_list[1].args[0]
    assert {call.args[0].split("/")[-1] for call in fetch.call_args_list[2:]} == {"2", "3"}


def test_anonymous_monori_rotates_one_lookup_per_tick() -> None:
    """Rate-limit anonymous requests without starving the second candidate."""
    module = runpy.run_path(str(SCRIPT.parents[2] / "monori-beta/config/reconcile.py"))
    cleanup = module["cleanup_previews"]
    token = Mock()
    token.is_file.return_value = False
    token.read_text.side_effect = FileNotFoundError
    clock = Mock()
    existing: dict[str, dict[str, object]] = {f"monori-pr-{i}": {} for i in (2, 3)}
    fetch = Mock(side_effect=[{"state": "open"}, {"state": "open"}])
    with patch.dict(cleanup.__globals__, GITHUB_TOKEN_FILE=token, datetime=clock, fetch=fetch):
        for tick in (0, 600):
            clock.now.return_value.timestamp.return_value = tick
            cleanup(existing, set())
    assert [call.args[0].split("/")[-1] for call in fetch.call_args_list] == ["2", "3"]
