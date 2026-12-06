#!/usr/bin/env python3
"""Offline staged four-node NetBird data-plane redundancy, not control-plane HA.

Every routing peer must have native admin INPUT ACL for its own WG address and
resource FORWARD ACL for remote WG addresses. No WG configuration/AllowedIPs edits.
"""

import importlib.util
import re
from pathlib import Path
from typing import cast

import yaml

ROOT = Path(__file__).resolve().parents[1]
HOSTS = ("socrat-0", "socrat-1", "socrat-2", "socrat-3")
NODE_ADDRESSES = {
    "socrat-0": "10.250.0.1/32",
    "socrat-1": "10.250.0.3/32",
    "socrat-2": "10.250.0.2/32",
    "socrat-3": "10.250.0.5/32",
}


def peer(host: str) -> "list[object]":
    """Render one node's peer manifests with server routes left enabled."""
    if host not in HOSTS:
        msg = "existing reviewed node required"
        raise ValueError(msg)
    spec = importlib.util.spec_from_file_location(
        "node_peer", ROOT / "scripts/netbird-host-peer.py"
    )
    if spec is None or spec.loader is None:
        msg = "cannot load the staged node peer renderer"
        raise RuntimeError(msg)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    docs = module.peer(host, admin_mesh=True)
    for entry in docs[1]["spec"]["template"]["spec"]["containers"][0]["env"]:
        if entry["name"] == "NB_DISABLE_SERVER_ROUTES":
            entry["value"] = "false"
    return cast("list[object]", docs)


def reviewed_id(value: object) -> bool:
    """Accept only honest non-reserved NetBird object ids."""
    return bool(
        isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9_-]+", value)
        and value.lower() not in ("all", "default")
    )


def router_body(node_group: object) -> "dict[str, object]":
    """Return the reviewed routing peer body referencing exact node agents."""
    if not reviewed_id(node_group):
        msg = "dedicated API group containing exact node agents required"
        raise ValueError(msg)
    return {
        "peer_groups": [node_group],
        "enabled": True,
        "masquerade": True,
        "metric": 80,
    }


def admin_input_policy(jwt_group: object, node_group: object) -> "dict[str, object]":
    """Accept own-node INPUT only for the genuine admin JWT group."""
    if not reviewed_id(jwt_group) or not reviewed_id(node_group) or jwt_group == node_group:
        msg = "separate genuine admin JWT and exact node destinations required"
        raise ValueError(msg)
    return {
        "name": "admin-nodes-local-input",
        "enabled": True,
        "description": "Own-node INPUT is distinct from remote resource FORWARD",
        "rules": [
            {
                "name": "admin-node-local-input",
                "enabled": True,
                "action": "accept",
                "protocol": "all",
                "bidirectional": False,
                "sources": [jwt_group],
                "destinations": [node_group],
            }
        ],
    }


def pilot_input_policy(jwt_group: object, node2_destination: object) -> "dict[str, object]":
    """Accept pilot SSH input to socrat-2 from a dedicated JWT group."""
    if (
        not reviewed_id(jwt_group)
        or not reviewed_id(node2_destination)
        or jwt_group == node2_destination
    ):
        msg = "separate genuine pilot JWT and exact node2 destination required"
        raise ValueError(msg)
    return {
        "name": "pilot-local-ssh-socrat-2",
        "enabled": True,
        "description": "Preserve pilot SSH when selected routing peer is destination host itself",
        "rules": [
            {
                "name": "pilot-native-ssh-input",
                "enabled": True,
                "action": "accept",
                "protocol": "tcp",
                "bidirectional": False,
                "sources": [jwt_group],
                "destinations": [node2_destination],
                "ports": ["2222"],
            }
        ],
    }


def manifests() -> "list[object]":
    """Render every staged node's peer manifests in reviewed order."""
    return [doc for host in HOSTS for doc in peer(host)]


if __name__ == "__main__":
    import sys

    yaml.safe_dump_all(manifests(), sys.stdout, sort_keys=False)
