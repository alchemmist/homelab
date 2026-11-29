"""Local parent/child freeze evidence rejection contracts."""

import copy

import pytest

from ci.quality.public_reconciliation_freeze import verify


def evidence():
    def app(name):
        return {
            "kind": "Application",
            "metadata": {"name": name, "namespace": "argocd", "uid": name,
                         "resourceVersion": "1"},
            "spec": {"syncPolicy": {"automated": {"enabled": False}}},
            "status": {"operationState": {"phase": "Succeeded", "finishedAt": "now"}},
        }
    return {"parent": app("parent"), "children": [app("child")]}


def test_complete_evidence():
    verify(evidence())


@pytest.mark.parametrize("role", ["parent", "child"])
@pytest.mark.parametrize("change", ["missing_status", "running", "terminating", "queued",
                                    "enabled", "implicit", "unfinished"])
def test_either_level_fails_closed(role, change):
    data = copy.deepcopy(evidence())
    app = data["parent"] if role == "parent" else data["children"][0]
    if change == "missing_status":
        del app["status"]
    elif change in {"running", "terminating"}:
        app["status"]["operationState"]["phase"] = change.title()
    elif change == "queued":
        app["operation"] = {}
    elif change == "enabled":
        app["spec"]["syncPolicy"]["automated"]["enabled"] = True
    elif change == "implicit":
        del app["spec"]["syncPolicy"]["automated"]["enabled"]
    else:
        del app["status"]["operationState"]["finishedAt"]
    with pytest.raises(ValueError):
        verify(data)


@pytest.mark.parametrize("data", [{}, {"children": []}, {"children": [{}]}])
def test_missing_evidence(data):
    with pytest.raises(ValueError):
        verify(data)
