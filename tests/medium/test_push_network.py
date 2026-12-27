"""Keep push transport policy separate from the direct worker and other runtimes."""

import ipaddress
import json

import pytest

from services.push_dispatch.network import policy
from services.push_dispatch.sidecar import IMAGE, patches


@pytest.mark.parametrize("app", ["blog-updates-worker", "wiki-openapi-worker"])
def test_runtime_boundary(app: str) -> None:
    """A Pod needs both rollout labels and may only receive n8n handoffs."""
    spec = json.loads(json.dumps(policy(app)))["spec"]
    patch = json.loads(json.dumps(patches(app, IMAGE)))[0]["spec"]["template"]
    assert spec["podSelector"]["matchLabels"] == {"app": app, "socrat.io/push-ledger": app}
    assert spec["podSelector"] == {"matchLabels": {"app": app, **patch["metadata"]["labels"]}}
    assert spec["policyTypes"] == ["Ingress", "Egress"]
    assert spec["ingress"] == [
        {
            "from": [
                {
                    "namespaceSelector": {
                        "matchLabels": {"kubernetes.io/metadata.name": "automation"}
                    },
                    "podSelector": {"matchLabels": {"app": n}},
                }
                for n in ("n8n", "n8n-worker")
            ],
            "ports": [{"protocol": "TCP", "port": 8081}],
        }
    ]
    dns, broker, ledger, model, https = spec["egress"]
    for rule, ns, labels, port in (
        (dns, "kube-system", {"k8s-app": "kube-dns"}, 53),
        (broker, "rabbitmq", {"app.kubernetes.io/name": "rabbitmq-common"}, 5671),
        (
            ledger,
            "postgres",
            {"cnpg.io/cluster": "pg-common", "cnpg.io/instanceRole": "primary"},
            5432,
        ),
        (
            model,
            "llm",
            {"app.kubernetes.io/instance": "litellm", "app.kubernetes.io/name": "litellm"},
            4000,
        ),
    ):
        assert rule["to"] == [
            {
                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": ns}},
                "podSelector": {"matchLabels": labels},
            }
        ]
        assert rule["ports"] == [
            {"protocol": p, "port": port} for p in (("UDP", "TCP") if port == 53 else ("TCP",))
        ]
    assert https["ports"] == [{"protocol": "TCP", "port": 443}]
    networks = {ipaddress.IPv4Network(peer["ipBlock"]["cidr"]) for peer in https["to"]}
    assert all(n.is_global and n.prefixlen >= 20 for n in networks)
    assert any(ipaddress.IPv4Address("140.82.121.5") in n for n in networks)
    assert any(ipaddress.IPv4Address("151.101.64.223") in n for n in networks) == (
        app == "wiki-openapi-worker"
    )


def test_unrelated_owner() -> None:
    """Do not silently expand the target list."""
    with pytest.raises(ValueError):
        policy("n8n")
