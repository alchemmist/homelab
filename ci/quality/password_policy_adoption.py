"""Offline acceptance of captured NL auxiliary policy adoption; no transport."""

from collections.abc import Mapping


def accepted(application: Mapping[str, object], policy: Mapping[str, object]) -> bool:
    """Require ownership, explicit opt-in and the exact bounded admission rule.

    Sync/health status is deliberately not an authorization signal.
    """
    try:
        return (
            application["metadata"]["name"] == "password-self-service"
            and application["spec"]["source"]["helm"]["parameters"]
            == [{"name": "allowNlFlannelPeer", "value": "true"}]
            and policy["apiVersion"] == "networking.k8s.io/v1"
            and policy["kind"] == "NetworkPolicy"
            and policy["metadata"]["name"] == "password-self-service-nl-peer"
            and policy["metadata"]["namespace"] == "identity"
            and policy["metadata"]["annotations"]["argocd.argoproj.io/tracking-id"]
            == "password-self-service:networking.k8s.io/NetworkPolicy:identity/password-self-service-nl-peer"
            and policy["spec"]
            == {
                "podSelector": {"matchLabels": {"app": "password-self-service"}},
                "policyTypes": ["Ingress"],
                "ingress": [
                    {
                        "from": [{"ipBlock": {"cidr": "10.42.0.0/32"}}],
                        "ports": [{"protocol": "TCP", "port": 8080}],
                    }
                ],
            }
        )
    except (KeyError, TypeError):
        return False
