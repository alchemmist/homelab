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
    root = app("root")
    root["spec"]["syncPolicy"]["automated"] = {"prune":True,"selfHeal":True}
    root["status"]["sync"] = {"status":"Synced"}
    return {"parent": root, "children": [app("traefik-moscow"), app("vpn-transit")]}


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
        app["spec"]["syncPolicy"]["automated"] = {}
    else:
        del app["status"]["operationState"]["finishedAt"]
    with pytest.raises(ValueError):
        verify(data)


@pytest.mark.parametrize("data", [{}, {"children": []}, {"children": [{}]}])
def test_missing_evidence(data):
    with pytest.raises(ValueError):
        verify(data)


@pytest.mark.parametrize("change", ["empty", "missing", "unrelated", "parent", "duplicate", "namespace"])
def test_exact_committed_scope(change):
    data = evidence()
    if change == "empty":
        data["children"] = []
    elif change == "missing":
        data["children"].pop()
    elif change == "unrelated":
        data["children"][0]["metadata"]["name"] = "other"
    elif change == "parent":
        data["parent"]["metadata"]["name"] = "other"
    elif change == "namespace":
        data["children"][0]["metadata"]["namespace"] = "other"
    else:
        data["children"].append(copy.deepcopy(data["children"][0]))
    with pytest.raises(ValueError):
        verify(data)
