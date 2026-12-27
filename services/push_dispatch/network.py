"""Render one offline policy for a labelled push gateway Pod, never a direct worker."""

import argparse
import json
import sys

from .sidecar import OWNERS

API = (
    "192.30.252.0/22",
    "185.199.108.0/22",
    "140.82.112.0/20",
    "143.55.64.0/20",
    "20.205.243.168/32",
    "20.87.245.6/32",
    "4.237.22.34/32",
    "4.228.31.149/32",
    "20.207.73.85/32",
    "20.27.177.116/32",
    "20.200.245.245/32",
    "20.175.192.149/32",
    "20.233.83.146/32",
    "20.29.134.17/32",
    "20.199.39.228/32",
    "20.217.135.0/32",
    "4.225.11.201/32",
    "20.250.119.72/32",
    "4.208.26.200/32",
    "20.26.156.210/32",
    "172.182.252.137/32",
    "4.249.131.166/32",
    "48.202.248.39/32",
    "48.204.201.2/32",
)
PYPI = tuple(f"151.101.{part}.223/32" for part in (0, 64, 128, 192))


def _peer(namespace: str, labels: dict[str, str]) -> dict[str, object]:
    return {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": namespace}},
        "podSelector": {"matchLabels": labels},
    }


def policy(tenant: str) -> dict[str, object]:
    """Keep the Common and external grants paired with a specific runtime."""
    if tenant not in OWNERS:
        raise ValueError
    external = API + (PYPI if tenant == "wiki-openapi-worker" else ())
    targets = [
        (5671, _peer("rabbitmq", {"app.kubernetes.io/name": "rabbitmq-common"})),
        (
            5432,
            _peer("postgres", {"cnpg.io/cluster": "pg-common", "cnpg.io/instanceRole": "primary"}),
        ),
        (
            4000,
            _peer(
                "llm",
                {"app.kubernetes.io/instance": "litellm", "app.kubernetes.io/name": "litellm"},
            ),
        ),
    ]
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": tenant + "-handoff", "namespace": "automation"},
        "spec": {
            "podSelector": {"matchLabels": {"app": tenant, "socrat.io/push-ledger": tenant}},
            "policyTypes": ["Ingress", "Egress"],
            "ingress": [
                {
                    "from": [_peer("automation", {"app": name}) for name in ("n8n", "n8n-worker")],
                    "ports": [{"protocol": "TCP", "port": 8081}],
                }
            ],
            "egress": [
                {
                    "to": [_peer("kube-system", {"k8s-app": "kube-dns"})],
                    "ports": [{"protocol": proto, "port": 53} for proto in ("UDP", "TCP")],
                },
                *(
                    {"to": [peer], "ports": [{"protocol": "TCP", "port": port}]}
                    for port, peer in targets
                ),
                {
                    "to": [{"ipBlock": {"cidr": block}} for block in external],
                    "ports": [{"protocol": "TCP", "port": 443}],
                },
            ],
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tenant", choices=tuple(OWNERS))
    sys.stdout.write(json.dumps(policy(parser.parse_args().tenant), indent=2) + "\n")
