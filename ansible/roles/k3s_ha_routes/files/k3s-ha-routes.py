"""Manage node route configuration for the k3s HA cluster."""

import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import cast

HOST_ROUTE_PREFIXLEN = 32


def run(*args: str) -> str:
    """Document the run operation."""
    return subprocess.check_output(args, text=True).strip()


def merge(values: "list[str]", additions: "list[str]") -> "list[str]":
    """Document the merge operation."""
    return list(dict.fromkeys(values + additions))


def update_config(original: str, routes: "dict[str, list[str]]") -> str:
    """Document the update config operation."""
    blocks = re.split(r"(?=^\s*\[Peer\]\s*$)", original, flags=re.MULTILINE)
    found = set()
    for index, block in enumerate(blocks):
        public_key = re.search(r"^\s*PublicKey\s*=\s*(\S+)\s*$", block, re.MULTILINE)
        if not public_key or public_key[1] not in routes:
            continue
        key = public_key[1]
        if key in found:
            msg = "Duplicate configured peer"
            raise ValueError(msg)
        found.add(key)
        allowed = re.search(r"^(\s*AllowedIPs\s*=\s*)([^\n]*)", block, re.MULTILINE)
        if not allowed:
            msg = "Missing configured AllowedIPs"
            raise ValueError(msg)
        values = [value.strip() for value in allowed[2].split(",") if value.strip()]
        updated = merge(values, routes[key])
        if updated != values:
            blocks[index] = block[: allowed.start(2)] + ", ".join(updated) + block[allowed.end(2) :]
    if found != set(routes):
        msg = "Requested peer absent from persistent configuration"
        raise ValueError(msg)
    return "".join(blocks)


def _parsed_routes(payload: str) -> "dict[str, list[str]]":
    """Parse the requested JSON payload into host-route groups per public key."""
    routes: dict[str, list[str]] = {}
    items = cast("list[dict[str, object]]", json.loads(payload))
    for item in items:
        network = ipaddress.IPv4Network(str(item["network"]), strict=True)
        if network.prefixlen != HOST_ROUTE_PREFIXLEN:
            msg = "Only host routes are supported"
            raise ValueError(msg)
        routes.setdefault(str(item["public_key"]), []).append(str(network))
    return routes


def _live_allowed_ips(interface: str) -> "dict[str, list[str]]":
    """Read the live allowed-ips table for the WireGuard interface."""
    live: dict[str, list[str]] = {}
    for line in run("wg", "show", interface, "allowed-ips").splitlines():
        key, values = line.split("\t", 1)
        live[key] = [] if values == "(none)" else values.replace(",", " ").split()
    return live


def _require_live_state(routes: "dict[str, list[str]]", live: "dict[str, list[str]]") -> None:
    """Reject missing peers or routes that already belong to another peer."""
    if not set(routes).issubset(live):
        msg = "Requested peer absent from live interface"
        raise ValueError(msg)
    for key, networks in live.items():
        if any(
            network in networks
            for target, values in routes.items()
            if target != key
            for network in values
        ):
            msg = "Host route already belongs to another peer"
            raise ValueError(msg)


def _write_config(config: Path, updated: str) -> None:
    """Atomically replace the WireGuard config after backing up the original."""
    backup = Path(str(config) + ".before-k3s-ha-" + str(time.time_ns()))
    shutil.copy2(config, backup)
    backup.chmod(0o600)
    descriptor, temporary_name = tempfile.mkstemp(dir=config.parent, prefix=".k3s-ha-")
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w") as stream:
            stream.write(updated)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(0o600)
        temporary.replace(config)
    finally:
        if temporary.exists():
            temporary.unlink()


def _apply_routes(
    interface: str,
    source: str,
    routes: "dict[str, list[str]]",
    live: "dict[str, list[str]]",
) -> bool:
    """Apply allowed-ips merges and host routes; return whether anything changed."""
    changed = False
    for key, networks in routes.items():
        allowed = merge(live[key], networks)
        if allowed != live[key]:
            run("wg", "set", interface, "peer", key, "allowed-ips", ",".join(allowed))
            changed = True
        for network in networks:
            current = cast(
                "list[dict[str, object]]",
                json.loads(run("ip", "-json", "route", "show", "exact", network)),
            )
            if not any(
                route.get("dev") == interface and route.get("prefsrc") == source
                for route in current
            ):
                run("ip", "route", "replace", network, "dev", interface, "src", source)
                changed = True
    return changed


def main() -> None:
    """Apply reviewed host routes for the HA cluster to a WireGuard interface."""
    interface, source, payload = sys.argv[1:]
    if not re.fullmatch(r"[a-zA-Z0-9_=+.-]{1,15}", interface):
        msg = "Invalid interface"
        raise ValueError(msg)
    ipaddress.IPv4Address(source)
    routes = _parsed_routes(payload)
    config = Path("/etc/wireguard") / (interface + ".conf")
    original = config.read_text()
    if re.search(r"^\s*SaveConfig\s*=\s*true\s*$", original, re.MULTILINE | re.IGNORECASE):
        msg = "SaveConfig must be disabled"
        raise ValueError(msg)
    updated = update_config(original, routes)
    live = _live_allowed_ips(interface)
    _require_live_state(routes, live)
    changed = updated != original
    if changed:
        _write_config(config, updated)
    changed = _apply_routes(interface, source, routes, live) or changed
    print(json.dumps({"changed": changed, "routes": sum(len(value) for value in routes.values())}))


if __name__ == "__main__":
    main()
