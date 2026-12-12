"""Rendered Monori identity: dedicated zero-RBAC account, no token mount."""

import subprocess
from pathlib import Path
from typing import cast

import yaml

ROOT = Path(__file__).resolve().parents[2]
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
        str(cast("dict[str, object]", item["metadata"])["name"]): item
        for item in _objects()
        if item["kind"] == "Deployment"
    }


def _pod_spec(deployments: dict[str, dict[str, object]], name: str) -> dict[str, object]:
    """Extract one rendered deployment's pod template spec."""
    spec = cast("dict[str, object]", deployments[name]["spec"])
    template = cast("dict[str, object]", spec["template"])
    return cast("dict[str, object]", template["spec"])


def test_monori_pods_use_dedicated_non_automounting_service_account() -> None:
    """No RBAC exists anywhere in the release and no token is mounted.

    The account itself must not self-mount, even for
    consumers that read the SA; identity plumbing only — the
    handoff gates, mounts and node placement stay as-is.
    """
    objects = _objects()
    service_account = next(item for item in objects if item["kind"] == "ServiceAccount")
    assert service_account["metadata"] == {"namespace": "monori", "name": "monori"}
    assert service_account["automountServiceAccountToken"] is False

    deployments = _deployments()
    assert set(deployments) >= WORKLOADS
    for name in sorted(WORKLOADS):
        pod = _pod_spec(deployments, name)
        assert pod["serviceAccountName"] == "monori", name
        assert pod["automountServiceAccountToken"] is False, name

    for name in sorted(WORKLOADS):
        pod = _pod_spec(deployments, name)
        assert pod["nodeSelector"] == {"kubernetes.io/hostname": "socrat-0"}, name


def test_no_rbac_objects_in_render() -> None:
    """A rendered release must not create Role/RoleBinding/ClusterRole objects."""
    kinds = {str(item["kind"]) for item in _objects()}
    assert "Role" not in kinds
    assert "RoleBinding" not in kinds
    assert "ClusterRole" not in kinds
    assert "ClusterRoleBinding" not in kinds
