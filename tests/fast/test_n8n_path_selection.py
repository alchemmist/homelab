"""Offline native editor/API route selection; never contact or execute n8n."""

from typing import cast

import pytest

from ci.quality.public_path_diff import path_diff

HOST = "n8n.socrat.alchemmist.xyz"
PARITY_OWNER_COUNT = 2
DEFAULT_PRIORITY = 100


def route(
    path: str, owner: str, priority: int = DEFAULT_PRIORITY, kind: str = "Prefix"
) -> dict[str, object]:
    """Build one ingress route row with owner and precedence spelled out."""
    return {
        "host": HOST,
        "path": path,
        "pathType": kind,
        "priority": priority,
        "owner": owner,
    }


def _g(value: object) -> "dict[str, object]":
    """Narrow one decoded finding row."""
    return cast("dict[str, object]", value)


@pytest.mark.parametrize("path", ["/rest", "/api/v1"])
def test_native_route_ties_are_not_parity(path: str) -> None:
    """Two owners matching the same segment are not editor API parity."""
    rows = [route("/", "editor", 1), route(path, "native"), route(path, "other")]
    findings = path_diff(rows, source_strict=True)
    boundary = next(_g(finding) for finding in findings if _g(finding)["witness"] == path)
    original = cast("list[object]", boundary["original"])
    candidate = cast("list[object]", boundary["candidate"])
    assert len(original) == PARITY_OWNER_COUNT
    assert len(candidate) == PARITY_OWNER_COUNT
    assert {_g(row)["owner"] for row in candidate} == {"native", "other"}


@pytest.mark.parametrize("path", ["/rest", "/api/v1"])
def test_native_character_prefix_extension_changes_owner(path: str) -> None:
    """A character-longer probe witness shifts prefix ownership back to the editor."""
    rows = [route("/", "editor", 1), route(path, "native")]
    findings = path_diff(rows, source_strict=False)
    boundary = next(
        _g(finding) for finding in findings if _g(finding)["witness"] == path + "-probe"
    )
    original = cast("list[object]", boundary["original"])
    candidate = cast("list[object]", boundary["candidate"])
    assert [_g(row)["owner"] for row in original] == ["native"]
    assert [_g(row)["owner"] for row in candidate] == ["editor"]


def test_native_segment_routes_with_explicit_precedence_have_parity() -> None:
    """Segment routes with explicit precedence produce no path-diff findings."""
    rows = [
        route("/", "editor", 1),
        route("/rest", "native"),
        route("/api/v1", "native"),
        route("/rest/login", "login", 200, "Exact"),
    ]
    assert path_diff(rows, source_strict=True) == []
