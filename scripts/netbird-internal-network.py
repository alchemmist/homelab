#!/usr/bin/env python3
"""Historical single-gateway compiler; current topology: netbird-redundant-access.py.

Retained for reviewed earlier migration fixtures, not a current reconciliation.
No apply, enrollment, secret creation, WG config/AllowedIPs or host route edits.
One existing-node NetBird gateway. Its own WG address uses a separate native
admin peer INPUT policy; remote WG addresses use resource FORWARD policies.
"""

import importlib.util
from pathlib import Path
from typing import cast

import yaml

ROOT = Path(__file__).resolve().parents[1]
ADMIN_GROUP = "netbird-internal-admins"
NS = "netbird-host-peers"
NETWORKS = {
    "socrat-0": (
        "wireguard-internal",
        ("10.250.0.1/32", "10.250.0.2/32", "10.250.0.3/32", "10.250.0.5/32"),
    ),
}
NODE_NAMES = {
    "10.250.0.1/32": "socrat-0",
    "10.250.0.2/32": "socrat-2",
    "10.250.0.3/32": "socrat-1",
    "10.250.0.5/32": "socrat-3",
}


def peers() -> list[dict[str, object]]:
    """Build the staged peer manifests with server routes re-enabled.

    Staged manifests stay at replicas=0; activation happens only
    through the separate guarded flow after live gates.
    """
    spec = importlib.util.spec_from_file_location(
        "machine_peers", ROOT / "scripts/netbird-host-peer.py"
    )
    if spec is None or spec.loader is None:
        msg = "netbird-host-peer module missing or unloadable"
        raise RuntimeError(msg)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    docs: list[dict[str, object]] = [
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": NS}}
    ]
    for host in NETWORKS:
        objects = mod.peer(host)
        deployment = objects[1]
        env = deployment["spec"]["template"]["spec"]["containers"][0]["env"]
        for e in env:
            if e["name"] == "NB_DISABLE_SERVER_ROUTES":
                e["value"] = "false"
        docs.extend(objects)
    return docs


def router_body(peer_id: str) -> dict[str, object]:
    """Build the network router enablement body for the exact enrolled peer."""
    if not peer_id:
        msg = "exact enrolled router peer ID required"
        raise ValueError(msg)
    return {"peer": peer_id, "enabled": True, "masquerade": True, "metric": 100}


def resource_body(
    host: str, address: str, *, local_input_authorized: bool = False
) -> dict[str, object]:
    """Build a reviewed /32 node resource body, guarding the gateway's own address."""
    if host not in NETWORKS or address not in NETWORKS[host][1]:
        msg = "only reviewed WG node /32 destinations allowed"
        raise ValueError(msg)
    if address == "10.250.0.1/32" and not local_input_authorized:
        msg = "gateway own address requires separately verified native admin INPUT policy"
        raise ValueError(msg)
    return {
        "name": "wg-" + NODE_NAMES[address],
        "description": "Existing wg-socrat node address; no LAN/pod/service/default routes",
        "address": address,
        "enabled": True,
        "groups": [],
    }


def policy_body(source_group: str, resource_id: str) -> dict[str, object]:
    """Build the admin-to-node policy body binding distinct source group and resource."""
    if not source_group or not resource_id or source_group == resource_id:
        msg = "distinct genuine admin JWT group and resource required"
        raise ValueError(msg)
    return {
        "name": "admin-wg-" + resource_id,
        "enabled": True,
        "description": (
            "Explicit administrators to one WireGuard node; "
            "native SSH/application authorization remains"
        ),
        "rules": [
            {
                "name": "admin-to-wg-node",
                "enabled": True,
                "action": "accept",
                "protocol": "all",
                "bidirectional": False,
                "sources": [source_group],
                "destinationResource": {"id": resource_id, "type": "host"},
            }
        ],
    }


def gateway_input_policy(source_group: str, gateway_destination_group: str) -> dict[str, object]:
    """Build the native gateway local INPUT ACL policy body for genuine admins."""
    if (
        not source_group
        or not gateway_destination_group
        or source_group == gateway_destination_group
    ):
        msg = "distinct genuine admin source and exact gateway destination required"
        raise ValueError(msg)
    return {
        "name": "admin-gateway-local-input",
        "enabled": True,
        "description": (
            "Native peer INPUT ACL for gateway own WG/local addresses; no observer grant"
        ),
        "rules": [
            {
                "name": "admin-local-input",
                "enabled": True,
                "action": "accept",
                "protocol": "all",
                "bidirectional": False,
                "sources": [source_group],
                "destinations": [gateway_destination_group],
            }
        ],
    }


def genuine_admin_group(groups: "list[dict[str, object]]") -> str:
    """Resolve the single authentic, resource-free admin JWT group from the listing."""
    candidates = [g for g in groups if g.get("name") == ADMIN_GROUP]
    if len(candidates) != 1 or candidates[0].get("issued") != "jwt":
        msg = (
            "real personally refreshed OIDC admin JWT group required; "
            "never synthesize API source group"
        )
        raise ValueError(msg)
    if candidates[0].get("resources"):
        msg = "admin source must not contain network resources"
        raise ValueError(msg)
    return cast("str", candidates[0]["id"])


if __name__ == "__main__":
    import sys

    yaml.safe_dump_all(peers(), sys.stdout, sort_keys=False)
