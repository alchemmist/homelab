"""Rendered private-gateway identity: dedicated zero-RBAC account, no token mount."""

import subprocess
from pathlib import Path
from typing import cast

import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts" / "private-gateway"


def _values() -> dict[str, object]:
    """Read the chart's own default values, the source of the node/IP list."""
    loaded = yaml.safe_load((CHART / "values.yaml").read_text())
    return dict(loaded) if isinstance(loaded, dict) else {}


def _objects() -> list[dict[str, object]]:
    rendered = subprocess.check_output(
        ["helm", "template", "private-gateway", str(CHART), "--namespace", "syncthing"],
        text=True,
    )
    return [item for item in yaml.safe_load_all(rendered) if isinstance(item, dict)]


def _pod(demon_set: dict[str, object]) -> dict[str, object]:
    """Walk to the DaemonSet's pod spec without indexing an untyped mapping."""
    spec = demon_set["spec"]
    assert isinstance(spec, dict)
    template = spec["template"]
    assert isinstance(template, dict)
    pod = template["spec"]
    assert isinstance(pod, dict)
    return pod


def test_private_gateway_pods_use_dedicated_non_automounting_service_account() -> None:
    """No RBAC exists anywhere in the release and no token is mounted.

    The account itself must not self-mount, even for consumers that read
    the SA. Nothing in the release grants rights: the account is
    intentionally bare. The change is identity plumbing only: host
    networking, probes, pull behaviour and mounts are unchanged.
    """
    objects = _objects()
    service_account = next(item for item in objects if item["kind"] == "ServiceAccount")
    assert service_account["metadata"] == {
        "namespace": "syncthing",
        "name": "private-gateway",
    }
    assert service_account["automountServiceAccountToken"] is False

    daemon_set = next(item for item in objects if item["kind"] == "DaemonSet")
    pod = _pod(daemon_set)
    assert pod["serviceAccountName"] == "private-gateway"
    assert pod["automountServiceAccountToken"] is False
    assert pod["hostNetwork"] is True
    assert pod["dnsPolicy"] == "Default"

    assert not [item for item in objects if item["kind"] in {"Role", "RoleBinding"}]

    container = _containers(pod)[0]
    assert container["name"] == "private-gui"
    assert "livenessProbe" in container
    assert "readinessProbe" in container
    mounts = {
        cast("str", item["name"])
        for item in cast("list[dict[str, object]]", container["volumeMounts"])
    }
    assert "private-nginx-config" in mounts
    assert "basic-auth" in mounts


def _containers(pod: dict[str, object]) -> list[dict[str, object]]:
    """Narrow the pod's regular containers out of the untyped render."""
    containers = pod["containers"]
    assert isinstance(containers, list)
    return [item for item in containers if isinstance(item, dict)]


def test_probe_targets_the_pods_own_nginx_on_every_gateway_node() -> None:
    """Each gateway pod watches its own nginx, not one hardcoded node.

    A second gateway node is what makes a shared probe address a defect;
    if the fleet ever shrinks to one node this test must be re-read, not
    deleted. A peer's WireGuard address would make one node's outage
    restart the healthy pod on the other node and never probe this pod's
    own nginx.
    """
    daemon_set = next(item for item in _objects() if item["kind"] == "DaemonSet")
    [container] = _containers(_pod(daemon_set))
    values = _values()
    nodes = values["nodes"]
    assert isinstance(nodes, list)
    node_ips = {str(item["wgIP"]) for item in nodes if isinstance(item, dict)}
    health_port = values["healthPort"]
    assert len(node_ips) > 1, "expected more than one gateway node to probe"
    for probe_name in ("readinessProbe", "livenessProbe"):
        probe = container[probe_name]
        assert isinstance(probe, dict)
        command = probe["exec"]["command"]
        assert isinstance(command, list)
        url = " ".join(str(item) for item in command if "healthz" in str(item))
        url = url.removeprefix("wget -qO- ")
        assert f"http://127.0.0.1:{health_port}/healthz" == url, probe_name
        assert not [ip for ip in node_ips if ip in url], probe_name


def test_no_rbac_objects_in_render() -> None:
    """A rendered release must not create Role/RoleBinding/ClusterRole objects."""
    kinds = {str(item["kind"]) for item in _objects()}
    assert "Role" not in kinds
    assert "RoleBinding" not in kinds
    assert "ClusterRole" not in kinds
    assert "ClusterRoleBinding" not in kinds
