#!/usr/bin/env python3
"""Render explicit inventory admission into Git-owned Argo CD node resources.

Offline only: no cluster/API writes, no credentials, no implicit removal or
identity replacement. Commit the resulting values with the inventory change.
"""

import argparse
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import cast

import yaml

ROOT = Path(__file__).resolve().parents[2]

type _JSON = dict[str, object]
spec = importlib.util.spec_from_file_location(
    "node_controller", ROOT / "ansible/scripts/netbird-node-reconcile.py"
)
if spec is None or spec.loader is None:
    msg = "netbird-node-reconcile module missing or unloadable"
    raise RuntimeError(msg)
node = importlib.util.module_from_spec(spec)
spec.loader.exec_module(node)


def child(doc: object, key: str) -> _JSON:
    """Return one nested JSON object as a typed view, refusing a value of another shape."""
    value = cast("_JSON", doc)[key]
    if not isinstance(value, dict):
        msg = f"{key} is not a JSON object"
        raise TypeError(msg)
    return cast("_JSON", value)


def field(doc: object, key: str) -> object:
    """Return one nested value from a JSON object, refusing a non-object document."""
    if not isinstance(doc, dict):
        msg = f"{key} requires a JSON object"
        raise TypeError(msg)
    return cast("_JSON", doc)[key]


def text(doc: object, key: str) -> str:
    """Return one nested string value, refusing a value of another shape."""
    value = field(doc, key)
    if not isinstance(value, str):
        msg = f"{key} is not a string"
        raise TypeError(msg)
    return value


def desired(values: _JSON, inventory: _JSON, image: str) -> list[str]:
    """Reconcile desired node resources for every Git-managed host in the inventory."""
    hosts: set[str] = set()

    def visit(group: str) -> None:
        entry = child(inventory, group)
        hosts.update(cast("list[str]", entry.get("hosts", [])))
        for child_group in cast("list[str]", entry.get("children", [])):
            visit(child_group)

    visit("Socrat")
    hostvars = child(child(inventory, "_meta"), "hostvars")
    node.require(hosts, "explicit Socrat inventory required")
    addresses: dict[str, str] = {}
    reserved: set[str] = set()
    for host in sorted(hosts):
        variables = child(hostvars, host)
        admin = child(variables, "wg_socrat_admin_clients")
        reserved.update(text(client, "address") for client in admin.values())
        enabled = variables.get("netbird_node_enabled", True)
        node.require(
            isinstance(enabled, bool),
            "netbird_node_enabled must be an explicit YAML boolean",
        )
        if not enabled:
            continue
        nodes = child(variables, "wg_socrat_nodes")
        node.require(host in nodes, "enabled node requires an explicit WG address")
        addresses[host] = text(nodes[host], "address")
    node.validate_config(
        {"nodes": addresses, "reserved_addresses": sorted(reserved), "image": image}
    )
    additions: list[str] = []
    resources = cast("list[_JSON]", values["resources"])
    bound = child(values, "nodes")
    for host, address in sorted(addresses.items()):
        old = bound.get(host)
        node.require(
            old is None or old == address,
            "bound node address change requires explicit retirement",
        )
        expected_keys = {
            ("PersistentVolumeClaim", node.NS, "machine-" + host),
            ("Deployment", node.NS, "machine-" + host),
        }
        found = {
            (r["kind"], child(r, "metadata").get("namespace"), child(r, "metadata")["name"])
            for r in resources
        } & expected_keys
        if old is not None:
            node.require(
                found == expected_keys,
                "partial Git identity resources; no silent repair",
            )
            continue
        node.require(not found, "unbound existing Git resources; explicit review required")
        kernel_only = cast(
            "bool", child(hostvars, host).get("netbird_kernel_wireguard_only", False)
        )
        docs = [
            cast("_JSON", doc)
            for doc in node.manifests(host, image, kernel_only=kernel_only)
        ]
        child(docs[0], "metadata")["annotations"] = {
            "argocd.argoproj.io/sync-options": "Prune=false,Delete=false"
        }
        resources.extend(docs)
        bound[host] = address
        additions.append(host)
    return additions


def main() -> int:
    """Render the Ansible inventory and apply or check desired node state."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--check", action="store_true")
    args = p.parse_args()
    run = subprocess.run(
        ["ansible-inventory", "--list"],
        cwd=ROOT / "ansible",
        capture_output=True,
        timeout=30,
        check=False,
    )
    node.require(
        run.returncode == 0,
        "inventory render failed; inspect locally without dumping hostvars",
    )
    inventory = json.loads(run.stdout)
    path = ROOT / "deploy/netbird/values.yaml"
    values = yaml.safe_load(path.read_text())
    im = json.loads((ROOT / "deploy/netbird/images.lock.json").read_text())["images"]["client"]
    image = cast("_JSON", im)
    additions = desired(
        cast("_JSON", values),
        cast("_JSON", inventory),
        f"{cast('str', image['repository'])}:{cast('str', image['tag'])}"
        f"@{cast('str', image['digest'])}",
    )
    if additions and args.check:
        print(json.dumps({"status": "git-values-update-required", "nodes": additions}))
        return 1
    if additions:
        path.write_text(
            "# Adopted existing objects; no Secret values or PVC contents."
            " Change through Git only.\n" + yaml.safe_dump(values, sort_keys=False, width=110)
        )
    print(
        json.dumps(
            {
                "status": "git-values-current",
                "added": additions,
                "next": "commit inventory and values; root/Argo CD deploys, Ansible only enrolls",
            }
        )
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        OSError,
        subprocess.SubprocessError,
    ):
        print(
            "Blocked: inspect inventory/bindings; no cluster writes were attempted",
            file=sys.stderr,
        )
        sys.exit(2)
