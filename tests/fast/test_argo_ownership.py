"""Verify the Argo/Kosm ownership check compares Kubernetes identities."""

from ci.check_argo_ownership import overlaps


def test_reject_cross_owner_overlap_across_api_versions() -> None:
    """Different API versions and defaulted namespaces keep the same resource identity."""
    before = {
        "apiVersion": "apps/v1beta2",
        "kind": "Deployment",
        "metadata": {"name": "backend"},
    }
    after = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "backend", "namespace": "demo"},
    }
    assert overlaps([("Kosm", "demo", [before]), ("Argo app", "other", [after])]) == [
        "apps/Deployment/demo/backend: Argo app, Kosm"
    ]
    assert overlaps([("Kosm", "other", [before]), ("Argo app", "other", [after])]) == []


def test_reject_cross_application_overlap_of_cluster_resource() -> None:
    """Cluster resources collide even when Applications target different namespaces."""
    role = {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": "ClusterRole",
        "metadata": {"name": "read-shared"},
    }
    assert overlaps([("Argo A", "a", [role]), ("Argo B", "b", [role])]) == [
        "rbac.authorization.k8s.io/ClusterRole//read-shared: Argo A, Argo B"
    ]
