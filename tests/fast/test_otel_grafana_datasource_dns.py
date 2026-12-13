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
    writes: list[dict[str, object]] = []
    target: dict[str, object] = {"data": {}}
    leaf = {k: base64.b64encode(k.encode()).decode() for k in ("tls.crt", "tls.key", "ca.crt")}

    def api(
        path: str,
        payload: object = None,
        method: str | None = None,
    ) -> dict[str, object]:
        if method == "PATCH":
            assert isinstance(payload, dict)
            writes.append(payload)
            target.update(payload)
        if path.endswith("/leaf"):
            return {"data": leaf}
        return target

    def tick() -> None:
        mirror["mirror_grafana_sources"](
            api, "/api/v1/namespaces/example", {"leafSecret": "leaf", "targetSecret": "target"}
        )

    tick()
    tick()
    assert len(writes) == 1

    def decoded_sources(secret: dict[str, object]) -> dict[str, list[dict[str, object]]]:
        data = secret["data"]
        assert isinstance(data, dict)
        encoded = data["otel-datasources.yaml"]
        assert isinstance(encoded, str)
        return cast("dict[str, list[dict[str, object]]]", json.loads(base64.b64decode(encoded)))

    sources = decoded_sources(writes[0])
    ports = {"loki": 3100, "tempo": 3200}
    assert {d["uid"] for d in sources["datasources"]} == set(ports)
    for d in sources["datasources"]:
        uid = d["uid"]
        assert isinstance(uid, str)
        assert (
            d["url"]
            == f"https://otel-{uid}.cattle-monitoring-system.svc.cluster.local:{ports[uid]}"
        )
        json_data = d["jsonData"]
        assert isinstance(json_data, dict)
        assert json_data["tlsAuth"]
        assert json_data["tlsAuthWithCACert"]
        assert not json_data["tlsSkipVerify"]

    initial_writes = len(writes)
    leaf["tls.crt"] = base64.b64encode(b"renewed").decode()
    tick()
    tick()
    assert len(writes) == initial_writes + 1
    renewed = decoded_sources(target)
    for d in sources["datasources"]:
        secure = d["secureJsonData"]
        assert isinstance(secure, dict)
        secure["tlsClientCert"] = "renewed"
    assert renewed == sources
