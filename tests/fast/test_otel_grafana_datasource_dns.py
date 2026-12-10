"""Check host renewal preserves datasource identity and authenticated DNS transport."""

import base64
import json
import runpy
from pathlib import Path


def test_mirrored_datasources_verify_service_dns() -> None:
    """Exercise the Secret writer using only synthetic certificate fields."""
    root = Path(__file__).resolve().parents[2]
    mirror = runpy.run_path(str(root / "ansible/scripts/otel-host-credentials.py"))
    writes = []

    def api(path, payload=None, method=None):
        if method == "PATCH":
            writes.append(payload)
        if path.endswith("/leaf"):
            return {"data": dict.fromkeys(("tls.crt", "tls.key", "ca.crt"), "dGVzdA==")}
        return {"data": {}}

    mirror["mirror_grafana_sources"](
        api,
        "/api/v1/namespaces/example",
        {
            "leafSecret": "leaf",
            "targetSecret": "target",
        },
    )
    sources = json.loads(base64.b64decode(writes[0]["data"]["otel-datasources.yaml"]))
    ports = {"loki": 3100, "tempo": 3200}
    assert {d["uid"] for d in sources["datasources"]} == set(ports)
    for d in sources["datasources"]:
        uid = d["uid"]
        assert (
            d["url"]
            == f"https://otel-{uid}.cattle-monitoring-system.svc.cluster.local:{ports[uid]}"
        )
        assert d["jsonData"]["tlsAuth"] and d["jsonData"]["tlsAuthWithCACert"]
        assert not d["jsonData"]["tlsSkipVerify"]
