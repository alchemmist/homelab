"""Captured-object acceptance is independent of Argo status."""

from copy import deepcopy

import pytest

from ci.quality.password_policy_adoption import accepted


def fixture():
    app = {"metadata": {"name": "password-self-service"}, "spec": {"source": {"helm": {"parameters": [{"name": "allowNlFlannelPeer", "value": "true"}]}}}}
    policy = {
        "apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
        "metadata": {"name": "password-self-service-nl-peer", "namespace": "identity", "annotations": {"argocd.argoproj.io/tracking-id": "password-self-service:networking.k8s.io/NetworkPolicy:identity/password-self-service-nl-peer"}},
        "spec": {"podSelector": {"matchLabels": {"app": "password-self-service"}}, "policyTypes": ["Ingress"], "ingress": [{"from": [{"ipBlock": {"cidr": "10.42.0.0/32"}}], "ports": [{"protocol": "TCP", "port": 8080}]}]},
    }
    return app, policy


def test_exact_capture_and_synced_alone():
    app, policy = fixture()
    assert accepted(app, policy)
    assert not accepted({"status": {"sync": {"status": "Synced"}}}, policy)


@pytest.mark.parametrize("change", ["tracking", "parameter", "cidr", "port", "empty"])
def test_rejects_unbounded_or_unowned_capture(change):
    app, policy = deepcopy(fixture())
    if change == "tracking":
        policy["metadata"]["annotations"] = {}
    elif change == "parameter":
        app["spec"]["source"]["helm"]["parameters"] = []
    elif change == "cidr":
        policy["spec"]["ingress"][0]["from"][0]["ipBlock"]["cidr"] = "10.42.0.0/24"
    elif change == "port":
        policy["spec"]["ingress"][0]["ports"][0]["port"] = 80
    else:
        policy["spec"]["ingress"] = []
    app["status"] = {"sync": {"status": "Synced"}}
    assert not accepted(app, policy)


def test_rendered_cold_contract_is_not_adoption():
    """Helm proves the cold contract; captured Argo ownership is separate."""
    import subprocess
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[2]
    app = yaml.safe_load(
        (root / "deploy/argocd/apps/password-self-service.yaml").read_text()
    )
    for enabled in (False, True):
        result = subprocess.run(
            ["helm", "template", "password-self-service",
             "charts/password-self-service", "--namespace", "identity",
             "--set", f"allowNlFlannelPeer={str(enabled).lower()}"],
            cwd=root, check=True, capture_output=True, text=True,
        )
        policy = next(
            doc for doc in yaml.safe_load_all(result.stdout)
            if doc and doc.get("kind") == "NetworkPolicy"
            and doc["metadata"]["name"] == "password-self-service-nl-peer"
        )
        assert bool(policy["spec"]["ingress"]) is enabled
        assert not accepted(app, policy)  # Rendering does not establish adoption.
        policy["metadata"].setdefault("annotations", {})[
            "argocd.argoproj.io/tracking-id"
        ] = fixture()[1]["metadata"]["annotations"]["argocd.argoproj.io/tracking-id"]
        assert accepted(app, policy) is enabled
        wrong_app = deepcopy(app)
        wrong_app["metadata"]["name"] = "other-application"
        assert not accepted(wrong_app, policy)
        policy["metadata"]["annotations"]["argocd.argoproj.io/tracking-id"] = (
            "other-application:networking.k8s.io/NetworkPolicy:identity/"
            "password-self-service-nl-peer"
        )
        assert not accepted(app, policy)
