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
