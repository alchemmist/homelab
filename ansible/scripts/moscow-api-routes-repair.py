#!/usr/bin/env python3
"""One-shot additive repair, no WG/interface/service restart or key mutation.

The __main__ block serializes the complete read/modify/write with
the local relay controller under an exclusive flock.
"""

import argparse
import fcntl
import hashlib
import ipaddress
import json
import os
import pathlib
import socket
import subprocess

CONFIG = pathlib.Path("/etc/wireguard/wg-socrat.conf")
ROOT = pathlib.Path("/var/lib/homelab-recovery/20261113-moscow-api-routes")
PEERS = {
    "V5a15CeZ//mVOdddiIGRI/CLDny6a1r22loXLMcQxkU=": "192.168.0.23/32",
    "b2yWaBu06tk67Tx1N1SUktl0DntkcnKU36tIKLiqM0c=": "192.168.0.24/32",
}


def run(*args: str) -> str:
    """Return the reviewed subprocess stdout after a checked run."""
    return subprocess.run(args, check=True, text=True, capture_output=True, timeout=10).stdout


def allowed_ips(text: str) -> dict[str, list[str]]:
    """Parse the live wg allowed-ips listing into a peer mapping."""
    result: dict[str, list[str]] = {}
    for line in text.splitlines():
        fields = line.split()
        if not fields:
            continue
        if fields[0] in result:
            msg = "Duplicate runtime peer"
            raise ValueError(msg)
        result[fields[0]] = [value for token in fields[1:] for value in token.split(",") if value]
    return result


def project(text: str) -> tuple[list[list[str]], dict[str, list[str]]]:
    """Split the boot config into blocks and parse its peer AllowedIPs."""
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in text.splitlines(keepends=True):
        if line.strip().startswith("[") and current:
            blocks.append(current)
            current = []
        current.append(line)
    if current:
        blocks.append(current)
    parsed = {}
    for block in blocks:
        if not any(line.strip() == "[Peer]" for line in block):
            continue
        fields = {
            line.split("=", 1)[0].strip(): line.split("=", 1)[1].strip()
            for line in block
            if "=" in line and not line.lstrip().startswith(("#", ";"))
        }
        key = fields["PublicKey"]
        if key in parsed:
            msg = "Duplicate peer"
            raise ValueError(msg)
        parsed[key] = [x.strip() for x in fields["AllowedIPs"].split(",")]
    return blocks, parsed


def _confirm_no_overlap(peers: dict[str, list[str]]) -> None:
    """Refuse any overlap between pinned HOME routes and other peers."""
    for key, networks in peers.items():
        for network in networks:
            for owner, target in PEERS.items():
                if key != owner and ipaddress.ip_network(target).overlaps(
                    ipaddress.ip_network(network, strict=False)
                ):
                    msg = "API address owned by another peer"
                    raise ValueError(msg)


def _render_config(blocks: list[list[str]], after: dict[str, list[str]]) -> str:
    """Rewrite each pinned peer's AllowedIPs line with the repaired routes."""
    output = []
    for block in blocks:
        fields = {
            line.split("=", 1)[0].strip(): line.split("=", 1)[1].strip()
            for line in block
            if "=" in line and not line.lstrip().startswith(("#", ";"))
        }
        key = fields.get("PublicKey")
        for line in block:
            if key in PEERS and line.split("=", 1)[0].strip() == "AllowedIPs":
                emitted = "AllowedIPs = " + ", ".join(after[key]) + "\n"
            else:
                emitted = line
            output.append(emitted)
    return "".join(output)


def candidate(text: str, runtime: dict[str, list[str]]) -> tuple[str, dict[str, list[str]]]:
    """Return the repaired config text and the expected post-apply peers."""
    blocks, peers = project(text)
    if peers != runtime:
        msg = "Boot/runtime AllowedIPs drift"
        raise ValueError(msg)
    if not set(PEERS) <= set(peers):
        msg = "Missing pinned HOME peer"
        raise ValueError(msg)
    _confirm_no_overlap(peers)
    after = {k: list(v) for k, v in peers.items()}
    for key, target in PEERS.items():
        if target not in after[key]:
            after[key].append(target)
    return _render_config(blocks, after), after


def atomic(path: pathlib.Path, data: bytes) -> None:
    """Publish file bytes atomically with the durable dir sync."""
    temp = path.with_name(path.name + ".repair-tmp")
    with temp.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    temp.chmod(0o600)
    temp.replace(path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    os.fsync(fd)
    os.close(fd)


def _refuse_unsafe_context() -> tuple[bytes, str]:
    """Refuse to run except as root on the designated host with a clean config."""
    if os.geteuid() != 0:
        msg = "Root required"
        raise RuntimeError(msg)
    if os.uname().nodename != "socrat-4":
        msg = "Wrong host"
        raise RuntimeError(msg)
    if CONFIG.is_symlink():
        msg = "Unowned boot config symlink"
        raise ValueError(msg)
    old = CONFIG.read_bytes()
    text = old.decode()
    if any(line.strip().lower() == "saveconfig = true" for line in text.splitlines()):
        msg = "SaveConfig would overwrite reviewed boot state"
        raise ValueError(msg)
    return old, text


def _refuse_existing_routes() -> None:
    """Refuse repair when an explicit route or attempt already exists.

    No route is added to a peer without checking the existing WG
    API transport first.
    """
    routes = {
        target: json.loads(run("ip", "-j", "route", "show", "exact", target))
        for target in PEERS.values()
    }
    for values in routes.values():
        if values:
            msg = "Existing explicit route/attempt; inspect, do not replace"
            raise ValueError(msg)
    for address in ("10.250.0.1", "10.250.0.3"):
        with socket.create_connection((address, 6443), timeout=3):
            pass


def _stage_intent(old: bytes, new: str, result: dict[str, object]) -> None:
    """Persist the reviewed intent and swap the boot config atomically."""
    if ROOT.exists():
        msg = "Existing recovery attempt; do not replay"
        raise ValueError(msg)
    ROOT.mkdir(parents=True, mode=0o700)
    atomic(ROOT / "intent.json", json.dumps(result).encode())
    atomic(ROOT / "before.conf", old)
    if CONFIG.read_bytes() != old:
        msg = "Concurrent boot config change"
        raise ValueError(msg)
    atomic(CONFIG, new.encode())


def _activate_routes(after: dict[str, list[str]]) -> None:
    """Apply the repaired allowed-ips and add the pinned HOME routes."""
    for key, target in PEERS.items():
        run("wg", "set", "wg-socrat", "peer", key, "allowed-ips", ",".join(after[key]))
        run("ip", "route", "add", target, "dev", "wg-socrat", "src", "10.250.0.40")


def _verify_routes() -> None:
    """Confirm kernel routes and live API reachability through the tunnel."""
    for target in PEERS.values():
        route = json.loads(run("ip", "-j", "route", "get", target.split("/")[0]))[0]
        if route.get("dev") != "wg-socrat" or route.get("prefsrc") != "10.250.0.40":
            msg = "Route verification failed"
            raise ValueError(msg)
        with socket.create_connection((target.split("/")[0], 6443), timeout=3):
            pass


def repair(*, apply: bool = False) -> dict[str, object]:
    """Run the reviewed additive repair and report its durable intent."""
    old, text = _refuse_unsafe_context()
    runtime = allowed_ips(run("wg", "show", "wg-socrat", "allowed-ips"))
    new, after = candidate(text, runtime)
    _refuse_existing_routes()
    result = {
        "host": "socrat-4",
        "targets": list(PEERS.values()),
        "before_sha256": hashlib.sha256(old).hexdigest(),
        "after_sha256": hashlib.sha256(new.encode()).hexdigest(),
        "apply": apply,
    }
    if not apply:
        return result
    _stage_intent(old, new, result)
    _activate_routes(after)
    _verify_routes()
    expected = allowed_ips(run("wg", "show", "wg-socrat", "allowed-ips"))
    if expected != after or CONFIG.read_text() != new:
        msg = "Postcondition drift"
        raise ValueError(msg)
    result["accepted"] = True
    atomic(ROOT / "accepted.json", json.dumps(result).encode())
    return result


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with pathlib.Path("/var/lib/homelab-vpn-transit/relay-failover/lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        print(json.dumps(repair(apply=args.apply)))
