"""Keep the node-specific gateway probe distinct from Syncthing device readiness."""

import subprocess
from pathlib import Path
from typing import TypedDict

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
NAME = "private-gateway-health-socrat-0"
ENABLE = "socrat0HealthDNS=true"


class _Metadata(TypedDict):
    name: str
    namespace: str
    labels: dict[str, str]


class _Resource(TypedDict, total=False):
    kind: str
    metadata: _Metadata
    spec: dict[str, object]
    data: dict[str, str]
    ports: list[dict[str, object]]
    endpoints: list[dict[str, object]]


def render(*settings: str) -> list[_Resource]:
    """Render the gateway in the same namespace as its Argo owner."""
    command = ["helm", "template", "private-gateway", "charts/private-gateway", "-n", "syncthing"]
    for setting in settings:
        command.extend(["--set", setting])
    return list(
        yaml.safe_load_all(subprocess.check_output(command, cwd=ROOT, stderr=subprocess.PIPE))
    )


def test_health_dns_is_additive_only() -> None:
    """No changes to the gateway Pod, listener or authentication when enabled."""
    base = render()
    application = ROOT / "deploy/argocd/apps/private-gateway.yaml"
    owner = next(yaml.safe_load_all(application.read_text()))["spec"]
    assert owner["destination"]["namespace"] == "syncthing"
    parameters = owner["source"]["helm"]["parameters"]
    assert {item["name"]: item["value"] for item in parameters}["socrat0HealthDNS"] == "true"
    enabled = render(*(f"{item['name']}={item['value']}" for item in parameters))
    assert [obj for obj in enabled if obj["metadata"]["name"] != NAME] == base
    extra = [obj for obj in enabled if obj["metadata"]["name"] == NAME]
    assert [obj["kind"] for obj in extra] == ["Service", "EndpointSlice"]
    service, endpoints = extra
    assert all(obj["metadata"]["namespace"] == "syncthing" for obj in extra)
    ports = [{"name": "http-health", "protocol": "TCP", "port": 18444}]
    assert service["spec"] == {"clusterIP": "None", "ports": ports}
    assert endpoints["metadata"]["labels"]["kubernetes.io/service-name"] == NAME
    assert endpoints["ports"] == ports
    assert endpoints["endpoints"] == [
        {"addresses": ["10.250.0.1"], "nodeName": "socrat-0", "conditions": {"ready": True}}
    ]
    config = next(obj["data"] for obj in base if obj["kind"] == "ConfigMap")
    assert "listen 10.250.0.1:18444;" in config["socrat-0.conf"]


@pytest.mark.parametrize(
    "bad",
    [
        "nodes[0].wgIP=192.168.0.23",
        "nodes[0].wgIP=10.250.0.3",
        "nodes[1].nodeName=socrat-0",
        "gatewayOnlyNodes={socrat-1}",
    ],
)
def test_reject_ambiguous_health_identity(bad: str) -> None:
    with pytest.raises(subprocess.CalledProcessError) as error:
        render(
            ENABLE,
            "nodes[0].nodeName=socrat-0,nodes[0].wgIP=10.250.0.1",
            "nodes[1].nodeName=socrat-1,nodes[1].wgIP=10.250.0.3",
            bad,
        )
    assert b"health DNS requires" in error.value.stderr
