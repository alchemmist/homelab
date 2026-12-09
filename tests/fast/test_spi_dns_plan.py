"""DNS enrollment plans must not publish, expose credentials, or accept drift."""

import json
import runpy
from pathlib import Path

import pytest


def test_plan_is_atomic_and_idempotent(monkeypatch):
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
            "ports": [
                {"name": "http", "port": 8080, "protocol": "TCP", "targetPort": "http"}
            ],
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
    w["activeVersionId"] = "older"
    with pytest.raises(ValueError, match="VERSION_DRIFT"):
        plan(w, svc)
