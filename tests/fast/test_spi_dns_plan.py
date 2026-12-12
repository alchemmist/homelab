"""DNS enrollment plans must not publish, expose credentials, or accept drift."""

import json
import runpy
from copy import deepcopy
from http import HTTPStatus
from pathlib import Path
from unittest.mock import Mock

import pytest


def test_plan_is_atomic_and_idempotent(monkeypatch: "pytest.MonkeyPatch") -> None:
    """Check both states and fail closed between them or on a newer draft."""
    folder = Path(__file__).resolve().parents[2] / "services/spi/integrations/n8n"
    monkeypatch.syspath_prepend(str(folder))
    mod = runpy.run_path(str(folder / "plan_service_dns.py"))
    contract = json.loads(mod["CONTRACT"].read_text())
    svc = {
        "metadata": {k: contract[k] for k in ("uid", "name", "namespace")},
        "spec": {
            "clusterIP": contract["cluster_ip"],
            "type": "ClusterIP",
            "selector": contract["selector"],
            "ports": [{"name": "http", "port": 8080, "protocol": "TCP", "targetPort": "http"}],
        },
    }
    w = json.loads(mod["TEMPLATE"].read_text())
    w.update(id=mod["WORKFLOW_ID"], active=True, versionId="rev", activeVersionId="rev")
    plan = mod["plan"]
    assert plan(w, svc)["changes"] == []
    for node in w["nodes"]:
        if node["name"] in mod["PATHS"]:
            node["parameters"]["url"] = (
                f"http://{contract['cluster_ip']}:8080/{mod['PATHS'][node['name']]}"
            )
            if node["name"] == "Claim Triage Job":
                with pytest.raises(ValueError, match="MIXED"):
                    plan(w, svc)
    changes = plan(w, svc)["changes"]
    assert len(changes) == len(mod["PATHS"])
    assert all(set(c) == {"nodeId", "from", "to"} for c in changes)
    verify_mod = runpy.run_path(str(folder / "verify_service_dns.py"))
    w.update(
        staticData=None,
        pinData={},
        activeVersion={
            "versionId": "rev",
            "nodes": deepcopy(w["nodes"]),
            "connections": w["connections"],
        },
    )
    after = deepcopy(w)
    after.update(
        nodes=verify_mod["expected_nodes"](w, svc),
        versionId="new",
        activeVersionId="new",
    )
    after["activeVersion"].update(versionId="new", nodes=deepcopy(after["nodes"]))
    requests = runpy.run_path(str(folder / "dns_save_request.py"))
    publish = runpy.run_path(str(folder / "publish_dns.py"))["save"]
    writes: list[object] = []

    def gate() -> None:
        return None

    assert not publish(w, svc, lambda: w, writes.append, gate, apply=False)["applied"]
    assert not writes
    reads = iter([w, after])
    assert publish(w, svc, lambda: next(reads), writes.append, gate, apply=True)[
        "verifiedChanges"
    ] == len(mod["PATHS"])
    assert writes == [requests["forward"](w, svc)]
    with pytest.raises(ValueError, match="PREIMAGE_DRIFT"):
        publish(w, svc, lambda: after, writes.append, gate, apply=True)
    assert len(writes) == 1
    assert requests["forward"](w, svc) == {
        "active": True,
        "versionId": "rev",
        "nodes": after["nodes"],
    }
    assert requests["reverse"](w, after, svc, published_version="new") == {
        "active": True,
        "versionId": "new",
        "nodes": w["nodes"],
    }
    with pytest.raises(ValueError, match="ROLLBACK_REVISION_DRIFT"):
        requests["reverse"](w, after, svc, published_version="stale")
    changed = deepcopy(after)
    changed["settings"]["executionTimeout"] = -123
    with pytest.raises(ValueError, match="STATE_DRIFT"):
        requests["reverse"](w, changed, svc, published_version="new")
    assert verify_mod["verify"](w, after, svc)["verifiedChanges"] == len(mod["PATHS"])
    after["activeVersion"]["nodes"][0]["credentials"] = {"unexpected": {"id": "fixture"}}
    with pytest.raises(ValueError, match="PUBLISHED_GRAPH_MISMATCH"):
        verify_mod["verify"](w, after, svc)
    w["activeVersionId"] = "older"
    with pytest.raises(ValueError, match="VERSION_DRIFT"):
        plan(w, svc)


def test_native_patch_accepts_empty_success_body_and_never_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = Path(__file__).resolve().parents[2] / "services/spi/integrations/n8n"
    monkeypatch.syspath_prepend(str(folder))
    publisher = runpy.run_path(str(folder / "publish_dns.py"))
    client = Mock()
    body = {"versionId": "approved"}
    for status in (200, 409):
        client.reset_mock()
        client.fetch.return_value.status = status
        if status == HTTPStatus.OK:
            publisher["native_request"](client, "PATCH", body)
        else:
            with pytest.raises(RuntimeError, match="NATIVE_HTTP_409"):
                publisher["native_request"](client, "PATCH", body)
        client.fetch.assert_called_once_with(
            publisher["URL"],
            method="PATCH",
            data=body,
            max_redirects=0,
            max_retries=0,
            timeout=10000,
        )
        client.fetch.return_value.json.assert_not_called()
