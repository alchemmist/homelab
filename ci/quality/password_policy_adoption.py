"""Offline acceptance of captured NL auxiliary policy adoption; no transport."""

from collections.abc import Mapping
from typing import cast


def accepted(application: Mapping[str, object], policy: Mapping[str, object]) -> bool:
    """Require ownership, explicit opt-in and the exact bounded admission rule.

    Sync/health status is deliberately not an authorization signal.
    """
    try:
        metadata = cast("Mapping[str, object]", application["metadata"])
        app_spec = cast("Mapping[str, object]", application["spec"])
        app_source = cast("Mapping[str, object]", app_spec["source"])
        app_helm = cast("Mapping[str, object]", app_source["helm"])
        policy_metadata = cast("Mapping[str, object]", policy["metadata"])
        policy_annotations = cast("Mapping[str, object]", policy_metadata["annotations"])
        tracking_id = (
            "password-self-service:networking.k8s.io/NetworkPolicy"
            ":identity/password-self-service-nl-peer"
        )
        return (
            metadata["name"] == "password-self-service"
            and app_helm["parameters"] == [{"name": "allowNlFlannelPeer", "value": "true"}]
            and policy["apiVersion"] == "networking.k8s.io/v1"
            and policy["kind"] == "NetworkPolicy"
            and policy_metadata["name"] == "password-self-service-nl-peer"
            and policy_metadata["namespace"] == "identity"
            and policy_annotations["argocd.argoproj.io/tracking-id"] == tracking_id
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
