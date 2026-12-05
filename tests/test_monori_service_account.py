"""Rendered Monori identity: dedicated zero-RBAC account, no token mount."""

import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "charts" / "monori"
WORKLOADS = {"monori", "monori-back", "monori-sync"}


def _objects() -> list[dict[str, object]]:
    rendered = subprocess.check_output(
        ["helm", "template", "monori", str(CHART), "--namespace", "monori"],
        text=True,
    )
    return [item for item in yaml.safe_load_all(rendered) if isinstance(item, dict)]


def _deployments() -> dict[str, dict[str, object]]:
    return {
        str(item["metadata"]["name"]): item
        for item in _objects()
        if item["kind"] == "Deployment"
    }


def test_monori_pods_use_dedicated_non_automounting_service_account() -> None:
    """No RBAC exists anywhere in the release and no token is mounted."""
    objects = _objects()
    service_account = next(item for item in objects if item["kind"] == "ServiceAccount")
    assert service_account["metadata"] == {"namespace": "monori", "name": "monori"}
    # The account itself must not self-mount, even for consumers that read the SA.
    assert service_account["automountServiceAccountToken"] is False

    deployments = _deployments()
    assert WORKLOADS <= set(deployments)
    for name in sorted(WORKLOADS):
        pod = deployments[name]["spec"]["template"]["spec"]
        assert pod["serviceAccountName"] == "monori", name
        assert pod["automountServiceAccountToken"] is False, name

    # Identity plumbing only: the handoff gates, mounts and node placement stay as-is.
    for name in sorted(WORKLOADS):
        pod = deployments[name]["spec"]["template"]["spec"]
        assert pod["nodeSelector"] == {"kubernetes.io/hostname": "socrat-0"}, name


def test_no_rbac_objects_in_render() -> None:
    """A rendered release must not create Role/RoleBinding/ClusterRole objects."""
    kinds = {str(item["kind"]) for item in _objects()}
    assert "Role" not in kinds
    assert "RoleBinding" not in kinds
    assert "ClusterRole" not in kinds
    assert "ClusterRoleBinding" not in kinds
