"""Rendered private-gateway identity: dedicated zero-RBAC account, no token mount."""

import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "charts" / "private-gateway"


def _objects() -> list[dict[str, object]]:
    rendered = subprocess.check_output(
        ["helm", "template", "private-gateway", str(CHART), "--namespace", "syncthing"],
        text=True,
    )
    return [item for item in yaml.safe_load_all(rendered) if isinstance(item, dict)]


def test_private_gateway_pods_use_dedicated_non_automounting_service_account() -> None:
    """No RBAC exists anywhere in the release and no token is mounted."""
    objects = _objects()
    service_account = next(item for item in objects if item["kind"] == "ServiceAccount")
    assert service_account["metadata"] == {
        "namespace": "syncthing",
        "name": "private-gateway",
    }
    # The account itself must not self-mount, even for consumers that read the SA.
    assert service_account["automountServiceAccountToken"] is False

    daemon_set = next(item for item in objects if item["kind"] == "DaemonSet")
    pod = daemon_set["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == "private-gateway"
    assert pod["automountServiceAccountToken"] is False

    # Nothing in the release grants rights: the account is intentionally bare.
    assert not [item for item in objects if item["kind"] in {"Role", "RoleBinding"}]

    # Identity plumbing only: host networking, probes, pull behaviour and mounts
    # are unchanged by this switch.
    assert pod["hostNetwork"] is True
    assert pod["dnsPolicy"] == "Default"
    container = pod["containers"][0]
    assert container["name"] == "private-gui"
    assert "livenessProbe" in container and "readinessProbe" in container
    mounts = {item["name"] for item in container["volumeMounts"]}
    assert {"private-nginx-config", "private-tls", "basic-auth"} <= mounts


def test_no_rbac_objects_in_render() -> None:
    """A rendered release must not create Role/RoleBinding/ClusterRole objects."""
    kinds = {str(item["kind"]) for item in _objects()}
    assert "Role" not in kinds
    assert "RoleBinding" not in kinds
    assert "ClusterRole" not in kinds
    assert "ClusterRoleBinding" not in kinds
