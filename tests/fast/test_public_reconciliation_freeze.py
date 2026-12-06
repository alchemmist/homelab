"""Local parent/child freeze evidence rejection contracts."""

import copy
from typing import cast

import pytest

from ci.quality.public_reconciliation_freeze import verify


def _g(value: object) -> "dict[str, object]":
    """Narrow one freeze evidence mapping to a typed document."""
    return cast("dict[str, object]", value)


def evidence() -> dict[str, object]:
    """Build one complete parent/child freeze evidence document."""

    def app(name: str) -> dict[str, object]:
        return {
            "kind": "Application",
            "metadata": {
                "name": name,
                "namespace": "argocd",
                "uid": name,
                "resourceVersion": "1",
            },
            "spec": {"syncPolicy": {"automated": {"enabled": False}}},
            "status": {"operationState": {"phase": "Succeeded", "finishedAt": "now"}},
        }

    root = app("root")
    _g(_g(root["spec"])["syncPolicy"])["automated"] = {"prune": True, "selfHeal": True}
    _g(root["status"])["sync"] = {"status": "Synced"}
    return {"parent": root, "children": [app("traefik-moscow"), app("vpn-transit")]}


def test_complete_evidence() -> None:
    verify(evidence())


@pytest.mark.parametrize(
    ("role", "change", "denial"),
    [
        ("parent", "missing_status", "parent must remain reconciled"),
        ("child", "missing_status", "missing or in-flight operation state"),
        ("parent", "running", "missing or in-flight operation state"),
        ("child", "running", "missing or in-flight operation state"),
        ("parent", "terminating", "missing or in-flight operation state"),
        ("child", "terminating", "missing or in-flight operation state"),
        ("parent", "queued", "queued operation"),
        ("child", "queued", "queued operation"),
        ("parent", "enabled", "parent must remain reconciled"),
        ("child", "enabled", "automatic reconciliation is not explicitly disabled"),
        ("parent", "implicit", "parent must remain reconciled"),
        ("child", "implicit", "automatic reconciliation is not explicitly disabled"),
        ("parent", "unfinished", "missing or in-flight operation state"),
        ("child", "unfinished", "missing or in-flight operation state"),
    ],
)
def test_either_level_fails_closed(role: str, change: str, denial: str) -> None:
    data = copy.deepcopy(evidence())
    children = cast("list[dict[str, object]]", data["children"])
    app = _g(data["parent"]) if role == "parent" else children[0]
    if change == "missing_status":
        del app["status"]
    elif change in {"running", "terminating"}:
        _g(_g(app["status"])["operationState"])["phase"] = change.title()
    elif change == "queued":
        app["operation"] = {}
    elif change == "enabled":
        _g(_g(_g(app["spec"])["syncPolicy"])["automated"])["enabled"] = True
    elif change == "implicit":
        _g(_g(app["spec"])["syncPolicy"])["automated"] = {}
    else:
        del _g(_g(app["status"])["operationState"])["finishedAt"]
    with pytest.raises(ValueError, match=denial):
        verify(data)


@pytest.mark.parametrize(
    ("data", "denial"),
    [
        ({}, "missing child evidence"),
        ({"children": []}, "missing child evidence"),
        ({"children": [{}]}, "wrong parent Application"),
    ],
)
def test_missing_evidence(data: object, denial: str) -> None:
    with pytest.raises(ValueError, match=denial):
        verify(data)


@pytest.mark.parametrize(
    ("change", "denial"),
    [
        ("empty", "missing child evidence"),
        ("missing", "incomplete or unrelated child Applications"),
        ("unrelated", "incomplete or unrelated child Applications"),
        ("parent", "wrong parent Application"),
        ("namespace", "incomplete or unrelated child Applications"),
        ("duplicate", "duplicate Application evidence"),
    ],
)
def test_exact_committed_scope(change: str, denial: str) -> None:
    data = evidence()
    children = cast("list[dict[str, object]]", data["children"])
    if change == "empty":
        data["children"] = []
    elif change == "missing":
        children.pop()
    elif change == "unrelated":
        _g(_g(_g(children[0])["metadata"]))["name"] = "other"
    elif change == "parent":
        _g(_g(_g(data["parent"])["metadata"]))["name"] = "other"
    elif change == "namespace":
        _g(_g(_g(children[0])["metadata"]))["namespace"] = "other"
    else:
        children.append(copy.deepcopy(children[0]))
    with pytest.raises(ValueError, match=denial):
        verify(data)
