"""Check host renewal preserves datasource identity and authenticated DNS transport."""

import base64
import json
import runpy
from pathlib import Path
from typing import cast


def test_mirrored_datasources_verify_service_dns() -> None:
    """Exercise the Secret writer using only synthetic certificate fields."""
    root = Path(__file__).resolve().parents[2]
    mirror = runpy.run_path(str(root / "ansible/scripts/otel-host-credentials.py"))
    writes: list[object] = []

    def api(
        path: str,
        payload: object = None,
        method: str | None = None,
    ) -> dict[str, object]:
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
    first_write = cast("dict[str, object]", writes[0])
    encoded = cast("str", cast("dict[str, object]", first_write["data"])["otel-datasources.yaml"])
    sources = json.loads(base64.b64decode(encoded))
    ports = {"loki": 3100, "tempo": 3200}
    assert {d["uid"] for d in sources["datasources"]} == set(ports)
    for d in sources["datasources"]:
        uid = d["uid"]
        assert (
            d["url"]
            == f"https://otel-{uid}.cattle-monitoring-system.svc.cluster.local:{ports[uid]}"
        )
        json_data = d["jsonData"]
        assert json_data["tlsAuth"]
        assert json_data["tlsAuthWithCACert"]
        assert not d["jsonData"]["tlsSkipVerify"]
