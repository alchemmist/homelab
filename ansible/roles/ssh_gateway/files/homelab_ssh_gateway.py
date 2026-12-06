#!/usr/bin/env python3

"""Reconcile SSH gateway port mappings for homelab nodes."""

import argparse
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path
from typing import cast

CONFIG = Path.home() / ".config/homelab/ssh-gateway.json"
STATE = Path.home() / ".local/state/homelab/ssh-mappings.json"
EXTERNAL_PORT_MIN = 1024
PORT_MIN = 1
PORT_MAX = 65535
SSH_BANNER_MAX_BYTES = 256
CONNECT_TIMEOUT_SECONDS = 3
UPNPC_TIMEOUT_SECONDS = 15


def _g(value: object) -> "dict[str, object]":
    """Narrow one decoded config mapping."""
    return cast("dict[str, object]", value)


def _l(value: object) -> "list[object]":
    """Narrow one decoded config list."""
    return cast("list[object]", value)


def load_config(path: Path) -> "dict[str, object]":
    """Validate the gateway config so reconciliation never acts on bad input."""
    config = _g(json.loads(path.read_text()))
    ports: set[object] = set()
    for raw_node in _l(config["nodes"]):
        node = _g(raw_node)
        if not re.fullmatch(r"socrat-\d+", cast("str", node["name"])):
            msg = "Invalid node name"
            raise ValueError(msg)
        ipaddress.IPv4Address(cast("str", node["address"]))
        external_port = cast("int", node["external_port"])
        if not EXTERNAL_PORT_MIN <= external_port <= PORT_MAX or external_port in ports:
            msg = "Invalid or duplicate external port"
            raise ValueError(msg)
        ports.add(external_port)
        server_ports = cast("list[int]", node["ports"])
        if not server_ports or any(not PORT_MIN <= port <= PORT_MAX for port in server_ports):
            msg = "Invalid server ports"
            raise ValueError(msg)
    ipaddress.IPv4Address(cast("str", config["gateway_address"]))
    return config


def ssh_port(node: "dict[str, object]") -> int:
    """Probe the node's ports and return the one answered by an SSH banner."""
    for port in cast("list[int]", node["ports"]):
        try:
            with socket.create_connection(
                (cast("str", node["address"]), port),
                timeout=CONNECT_TIMEOUT_SECONDS,
            ) as peer:
                peer.settimeout(CONNECT_TIMEOUT_SECONDS)
                if peer.recv(SSH_BANNER_MAX_BYTES).startswith(b"SSH-"):
                    return port
        except OSError:
            continue
    msg = f"No SSH listener on {node['name']} ({node['address']})"
    raise RuntimeError(msg)


def _reconcile_node(
    config: "dict[str, object]",
    prefix: "list[str]",
    mappings: "dict[int, tuple[str, int, str]]",
    owned: "dict[str, list[object]]",
    node: "dict[str, object]",
) -> None:
    """Add or refresh the port mapping for one managed SSH node."""
    port = ssh_port(node)
    address = str(node["address"])
    if node.get("relay", False):
        address = str(config["gateway_address"])
        port = cast("int", node["external_port"])
    description = "homelab-ssh-" + cast("str", node["name"])
    external_port = cast("int", node["external_port"])
    existing = mappings.get(external_port)
    if existing and existing[:2] == (address, port):
        owned[str(external_port)] = [address, port]
        print(
            f"{node['name']}: {node['external_port']} -> {address}:{port} (present)",
            flush=True,
        )
        return

    def roll_back() -> None:
        """Restore the previous mapping after a failed replacement."""
        if existing:
            try:
                subprocess.run(
                    [
                        *prefix,
                        "-e",
                        existing[2],
                        "-a",
                        existing[0],
                        str(existing[1]),
                        str(external_port),
                        "TCP",
                        "0",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=UPNPC_TIMEOUT_SECONDS,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError) as error:
                message = f"Rollback failed for {node['name']}: {error}"
                print(message, file=sys.stderr)

    if existing:
        if existing[2] != description and owned.get(str(external_port)) != list(existing[:2]):
            msg = "External port is occupied by an unmanaged mapping"
            raise RuntimeError(msg)
        subprocess.run(
            [*prefix, "-d", str(external_port), "TCP"],
            capture_output=True,
            text=True,
            timeout=UPNPC_TIMEOUT_SECONDS,
            check=True,
        )
    command = [
        *prefix,
        "-e",
        description,
        "-a",
        address,
        str(port),
        str(external_port),
        "TCP",
        "0",
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=UPNPC_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        roll_back()
        raise
    expected = (
        f"external {config['external_address']}:{external_port} TCP "
        f"is redirected to internal {address}:{port}"
    )
    if result.returncode or expected not in result.stdout:
        roll_back()
        raise RuntimeError(result.stdout.strip() + "\n" + result.stderr.strip())
    owned[str(external_port)] = [address, port]
    print(f"{node['name']}: {external_port} -> {address}:{port}", flush=True)


def reconcile(config: "dict[str, object]") -> None:
    """Reconcile every managed node's forwarded SSH port mapping."""
    prefix = ["upnpc", "-u", cast("str", config["router_description"])]
    listing = subprocess.run(
        [*prefix, "-l"],
        capture_output=True,
        text=True,
        timeout=UPNPC_TIMEOUT_SECONDS,
        check=False,
    )
    if (
        listing.returncode
        or f"ExternalIPAddress = {config['external_address']}" not in listing.stdout
    ):
        raise RuntimeError("Cannot read mappings from the expected gateway: " + listing.stdout)
    mappings = {
        int(port): (address, int(internal_port), description)
        for port, address, internal_port, description in re.findall(
            r"^\s*\d+\s+TCP\s+(\d+)->([0-9.]+):(\d+)\s+'([^']*)'", listing.stdout, re.MULTILINE
        )
    }
    owned: dict[str, list[object]] = (
        cast("dict[str, list[object]]", json.loads(STATE.read_text())) if STATE.exists() else {}
    )
    errors: list[str] = []
    for raw_node in _l(config["nodes"]):
        node = _g(raw_node)
        try:
            _reconcile_node(config, prefix, mappings, owned, node)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            errors.append(f"{node['name']}: {error}")
    STATE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = STATE.with_suffix(".tmp")
    temporary.write_text(json.dumps(owned, indent=2) + "\n")
    temporary.replace(STATE)
    if errors:
        raise RuntimeError("\n".join(errors))


def relay(config: "dict[str, object]", name: str) -> None:
    """Relay interactive SSH to one reviewed relay node, replacing this process."""
    raw_nodes = (
        raw_node
        for raw_node in _l(config["nodes"])
        if _g(raw_node)["name"] == name and _g(raw_node).get("relay")
    )
    node = _g(next(raw_nodes))
    port = ssh_port(node)
    os.execv(
        "/usr/bin/socat", ["socat", "STDIO", f"TCP:{node['address']}:{port},connect-timeout=10"]
    )


def main() -> None:
    """Run the requested reconcile or relay action."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("action", choices=["reconcile", "relay"])
    parser.add_argument("node", nargs="?")
    args = parser.parse_args()
    config = load_config(args.config)
    if args.action == "relay":
        if not args.node:
            parser.error("relay requires a node name")
        relay(config, args.node)
    else:
        reconcile(config)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, StopIteration, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
