"""Captured-object acceptance is independent of Argo status.

Annotations captures the Argo tracking annotation the policy
receives, and IngressRule describes one ingress admission rule.
"""

from copy import deepcopy
from typing import NotRequired, TypedDict

import pytest

from ci.quality.password_policy_adoption import accepted

Annotations = TypedDict("Annotations", {"argocd.argoproj.io/tracking-id": str}, total=False)


class PolicyMeta(TypedDict):
    """Metadata that the acceptance gate pins on the network policy."""

    name: str
    namespace: NotRequired[str]
    annotations: NotRequired[Annotations]


class Port(TypedDict):
    """One bounded admission port."""

    protocol: str
    port: int


class IpBlock(TypedDict):
    """One bounded admission CIDR."""

    cidr: str


class PeerSource(TypedDict):
    """One ingress peer source."""

    ipBlock: IpBlock


IngressRule = TypedDict("IngressRule", {"from": "list[PeerSource]", "ports": "list[Port]"})


class PolicySpec(TypedDict):
    """The exact reviewed policy spec."""

    podSelector: dict[str, dict[str, str]]
    policyTypes: list[str]
    ingress: list[IngressRule]


class Policy(TypedDict):
    """The captured network policy fixture."""

    apiVersion: str
    kind: str
    metadata: PolicyMeta
    spec: PolicySpec


class Parameter(TypedDict):
    """One Helm parameter asserted by the gate."""

    name: str
    value: str


class Helm(TypedDict):
    """Helm source carrying the opt-in parameters."""

    parameters: list[Parameter]


class Source(TypedDict):
    """Application source descriptor."""

    helm: Helm


class AppSpec(TypedDict):
    """Application spec asserted by the gate."""

    source: Source


class SyncStatus(TypedDict):
    """Argo sync status deliberately ignored by the gate."""

    status: str


class AppStatus(TypedDict):
    """Argo application status block."""

    sync: SyncStatus


class AppMeta(TypedDict):
    """Application metadata with the owning name."""

    name: str


class Application(TypedDict):
    """Application fixture carrying metadata, spec and optional status."""

    metadata: AppMeta
    spec: AppSpec
    status: NotRequired[AppStatus]


def fixture() -> "tuple[Application, Policy]":
    app: Application = {
        "metadata": {"name": "password-self-service"},
        "spec": {
            "source": {"helm": {"parameters": [{"name": "allowNlFlannelPeer", "value": "true"}]}}
        },
    }
    policy: Policy = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {
            "name": "password-self-service-nl-peer",
            "namespace": "identity",
            "annotations": {
                "argocd.argoproj.io/tracking-id": (
                    "password-self-service:networking.k8s.io/NetworkPolicy:"
                    "identity/password-self-service-nl-peer"
                )
            },
        },
        "spec": {
            "podSelector": {"matchLabels": {"app": "password-self-service"}},
            "policyTypes": ["Ingress"],
            "ingress": [
                {
                    "from": [{"ipBlock": {"cidr": "10.42.0.0/32"}}],
                    "ports": [{"protocol": "TCP", "port": 8080}],
                }
            ],
        },
    }
    return app, policy


def test_exact_capture_and_synced_alone() -> None:
    """Only the exact owned and opt-in capture is accepted by itself."""
    app, policy = fixture()
    assert accepted(app, policy)
    assert not accepted({"status": {"sync": {"status": "Synced"}}}, policy)


@pytest.mark.parametrize("change", ["tracking", "parameter", "cidr", "port", "empty"])
def test_rejects_unbounded_or_unowned_capture(change: str) -> None:
    """Every drift from the bounded reviewed capture is refused."""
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


def test_rendered_cold_contract_is_not_adoption() -> None:
    """Helm proves the cold contract; captured Argo ownership is separate.

    Rendering does not establish adoption.
    """
    import subprocess
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[2]
    app = yaml.safe_load((root / "deploy/argocd/apps/password-self-service.yaml").read_text())
    for enabled in (False, True):
        result = subprocess.run(
            [
                "helm",
                "template",
                "password-self-service",
                "charts/password-self-service",
                "--namespace",
                "identity",
                "--set",
                f"allowNlFlannelPeer={str(enabled).lower()}",
            ],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        )
        policy = next(
            doc
            for doc in yaml.safe_load_all(result.stdout)
            if doc
            and doc.get("kind") == "NetworkPolicy"
            and doc["metadata"]["name"] == "password-self-service-nl-peer"
        )
        assert bool(policy["spec"]["ingress"]) is enabled
        assert not accepted(app, policy)
        policy["metadata"].setdefault("annotations", {})["argocd.argoproj.io/tracking-id"] = (
            fixture()[1]["metadata"]["annotations"]["argocd.argoproj.io/tracking-id"]
        )
        assert accepted(app, policy) is enabled
        wrong_app = deepcopy(app)
        wrong_app["metadata"]["name"] = "other-application"
        assert not accepted(wrong_app, policy)
        policy["metadata"]["annotations"]["argocd.argoproj.io/tracking-id"] = (
            "other-application:networking.k8s.io/NetworkPolicy:identity/"
            "password-self-service-nl-peer"
        )
        assert not accepted(app, policy)
