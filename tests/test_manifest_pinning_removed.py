"""A high-privilege finding is never pinnable by an out-of-band provider.

The earlier draft let a registry entry whose only evidence was "the bound
ServiceAccount exists" silence `cluster-admin-role-binding`. Existence proves
nothing about necessity, and the corpus used to satisfy existence included
`tests/fixtures`, so a fixture object could silence a real release. The whole
mechanism is removed; these tests pin the consequence so it cannot silently
return: `charts.py` exposes no provider/pin surface at all, and the Rancher
cluster-admin binding still produces its finding from the rendered object.
"""

import inspect

from ci.quality import charts
from ci.quality.charts import (
    kube_lint,
    object_findings,
    policies,
    policy_findings,
    render,
    targets,
)


def mapping(value: object) -> dict[str, object]:
    assert isinstance(value, dict)
    return value


CLUSTER_ADMIN = {
    "apiVersion": "rbac.authorization.k8s.io/v1",
    "kind": "ClusterRoleBinding",
    "metadata": {"name": "rancher-admin", "namespace": "cattle-system"},
    "roleRef": {"kind": "ClusterRole", "name": "cluster-admin"},
    "subjects": [{"kind": "ServiceAccount", "name": "rancher", "namespace": "cattle-system"}],
}


def test_no_provider_or_pin_surface_is_exposed() -> None:
    """The registry machinery has no public entry point to reach a gate."""
    for name in (
        "provider_registry",
        "provider_corpus",
        "provider_documents",
        "provider_satisfied",
        "Pins",
        "REGISTRABLE_CHECKS",
        "REFERENCING_CHECKS",
        "ObjectIdentity",
        "stated_provider",
    ):
        assert not hasattr(charts, name), name


def test_provider_corpus_symbols_are_gone_from_source() -> None:
    """No `tests/fixtures` corpus path or delivery-only toggle remains anywhere."""
    source = inspect.getsource(charts)
    assert "tests/fixtures" not in source
    assert "delivery_only" not in source
    assert "provider_corpus" not in source


def test_cluster_admin_binding_is_reported_from_the_object_itself() -> None:
    rules = {rule for rule, _message in policies(CLUSTER_ADMIN)}
    assert "cluster-admin-role-binding" in rules


def test_policy_findings_has_no_pin_parameter() -> None:
    assert "pins" not in inspect.signature(policy_findings).parameters
    assert "pins" not in inspect.signature(kube_lint).parameters
    assert "pins" not in inspect.signature(object_findings).parameters


def test_rancher_cluster_admin_binding_still_blocks_offline() -> None:
    target = next(item for item in targets() if item["id"] == "rancher-0")
    documents = render(target)
    assert documents is not None
    objects = [mapping(doc) for doc in documents]
    binding = next(
        obj
        for obj in objects
        if obj["kind"] == "ClusterRoleBinding" and mapping(obj["metadata"])["name"] == "rancher"
    )
    assert mapping(mapping(binding["roleRef"]))["name"] == "cluster-admin"
    assert any(rule == "cluster-admin-role-binding" for rule, _ in policies(binding))
