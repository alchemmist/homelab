"""Offline native editor/API route selection; never contact or execute n8n."""

import pytest

from ci.quality.public_path_diff import path_diff

HOST = "n8n.socrat.alchemmist.xyz"


def route(path, owner, priority=100, kind="Prefix"):
    return dict(host=HOST, path=path, pathType=kind, priority=priority, owner=owner)


@pytest.mark.parametrize("path", ["/rest", "/api/v1"])
def test_native_route_ties_are_not_parity(path):
    rows = [route("/", "editor", 1), route(path, "native"), route(path, "other")]
    findings = path_diff(rows, source_strict=True)
    boundary = next(f for f in findings if f["witness"] == path)
    assert len(boundary["original"]) == len(boundary["candidate"]) == 2
    assert {r["owner"] for r in boundary["candidate"]} == {"native", "other"}


@pytest.mark.parametrize("path", ["/rest", "/api/v1"])
def test_native_character_prefix_extension_changes_owner(path):
    rows = [route("/", "editor", 1), route(path, "native")]
    findings = path_diff(rows, source_strict=False)
    boundary = next(f for f in findings if f["witness"] == path + "-probe")
    assert [r["owner"] for r in boundary["original"]] == ["native"]
    assert [r["owner"] for r in boundary["candidate"]] == ["editor"]


def test_native_segment_routes_with_explicit_precedence_have_parity():
    rows = [route("/", "editor", 1), route("/rest", "native"),
            route("/api/v1", "native"), route("/rest/login", "login", 200, "Exact")]
    assert path_diff(rows, source_strict=True) == []
