"""Validate the Git-owned Service VIP before native workflow enrollment.

No DNS monkeypatch, external IP, Pod IP, credential transport or HTTP retry.
The Helm service address must be pinned to this existing VIP before activation.
Service recreation/selector/address drift requires explicit operator review.
"""

from __future__ import annotations

import ipaddress
import json
from pathlib import Path
from typing import cast

CONTRACT = Path(__file__).with_name("worker-service.json")
SERVICE_PORT = 8080
PATHS = {
    "Claim Triage Job": "claim",
    "Match Open SPI": "match",
    "Collect Evidence": "collect",
    "Analyze Incident": "analyze",
    "Publish SPI": "publish",
}


def validate_service(service: dict[str, object], contract: dict[str, object] | None = None) -> str:
    """Fail unless the Service matches the pinned Git-owned VIP contract exactly."""
    c = contract or json.loads(CONTRACT.read_text())
    m = cast("dict[str, object]", service.get("metadata", {}))
    s = cast("dict[str, object]", service.get("spec", {}))
    ip = ipaddress.ip_address(cast("str", c["cluster_ip"]))
    expected = [{"name": "http", "port": SERVICE_PORT, "protocol": "TCP", "targetPort": "http"}]
    if (
        c.get("contract") != 1
        or ip not in ipaddress.ip_network("10.43.0.0/16")
        or c.get("name") != "spi-triage"
        or c.get("namespace") != "automation"
        or c.get("port") != SERVICE_PORT
        or any(m.get(k) != c[k] for k in ("namespace", "name", "uid"))
        or s.get("clusterIP") != str(ip)
        or s.get("type") != "ClusterIP"
        or s.get("selector") != {"app": "spi-triage"}
        or s.get("ports") != expected
    ):
        msg = "SPI_SERVICE_IDENTITY_MISMATCH"
        raise ValueError(msg)
    return "http://spi-triage.automation.svc.cluster.local:8080"


def validate_workflow(workflow: dict[str, object], base: str) -> bool:
    """Fail unless each reviewed node posts to the pinned service URL."""
    nodes = {n["name"]: n for n in cast("list[dict[str, object]]", workflow["nodes"])}
    for name, path in PATHS.items():
        n = nodes[name]
        params = cast("dict[str, object]", n["parameters"])
        if (
            n["type"] != "n8n-nodes-base.httpRequest"
            or params["url"] != base + "/" + path
            or params["method"] != "POST"
            or n.get("retryOnFail", False)
        ):
            msg = "SPI_ENDPOINT_CONTRACT_MISMATCH"
            raise ValueError(msg)
    return True
