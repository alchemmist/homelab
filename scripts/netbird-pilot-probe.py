#!/usr/bin/env python3
"""Read-only TCP/TLS probes from a PILOT CLIENT; no enrollment, SSH login or fail injection.

A blocked socket alone does NOT prove policy enforcement: retain concurrent healthy-target
and non-revoked-client controls. Failover identity/timing and existing sessions need the runbook.
"""

import argparse
import importlib.util
import ipaddress
import json
import socket
import ssl
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "netbird_pilot", Path(__file__).with_name("netbird-pilot.py")
)
if SPEC is None or SPEC.loader is None:
    failure = "netbird-pilot module missing or unloadable"
    raise SystemExit(failure)
nb = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(nb)

MAX_ATTEMPTS = 30
MAX_INTERVAL_SECONDS = 60
MAX_PORT = 65535


def probe(
    ip: str,
    port: int,
    dns_name: "str | None" = None,
    *,
    tls: bool = False,
    timeout: float = 4,
) -> "dict[str, object]":
    """Connect once and record only class-level reachability evidence, no payloads.

    No response bodies, certificates or credentials are ever
    recorded; only the exception class name is kept.
    """
    started = time.monotonic()
    result = {"ip": ip, "port": port, "tcp_connected": False, "tls_verified": False}
    try:
        with socket.create_connection((ip, port), timeout=timeout) as raw:
            result["tcp_connected"] = True
            if tls:
                with ssl.create_default_context().wrap_socket(raw, server_hostname=dns_name):
                    result["tls_verified"] = True
    except (OSError, ssl.SSLError) as exc:
        result["error_class"] = type(exc).__name__
    result["duration_seconds"] = round(time.monotonic() - started, 3)
    return result


def _validated_resource(resource: object) -> "tuple[str, list[object]]":
    """Return the assert-checked network address and ports of one probe resource."""
    if not isinstance(resource, dict):
        failure = "probe resource must be a mapping"
        raise TypeError(failure)
    ip = str(ipaddress.ip_network(str(resource["address"])).network_address)
    ports = resource["ports"]
    if not isinstance(ports, list):
        failure = "probe resource ports must form a list"
        raise TypeError(failure)
    return ip, ports


def _dns_matches(resource: "dict[str, object]", ip: str, expect: str) -> bool:
    """Return whether the resource DNS name resolves to its exact network address.

    A DNS failure must never turn an expected denial into a
    pass.
    """
    if expect != "allow" or not resource.get("dns_name"):
        return True
    try:
        resolved = {x[4][0] for x in socket.getaddrinfo(str(resource["dns_name"]), None)}
    except OSError:
        return False
    return resolved == {ip}


def run(
    c: "dict[str, object]",
    expect: str,
    phase: str,
    attempts: int = 1,
    interval: float = 2,
    negative: "dict[str, object] | None" = None,
) -> "list[dict[str, object]]":
    """Probe with retries until the expected allow/deny outcome is observed."""
    results: list[dict[str, object]] = []
    for attempt in range(attempts):
        resources = c["resources"] if negative is None else [negative]
        if not isinstance(resources, list):
            failure = "probe resources must form a list"
            raise TypeError(failure)
        for r in resources:
            ip, ports = _validated_resource(r)
            if not isinstance(r, dict):
                continue
            dns_ok = _dns_matches(r, ip, expect)
            for raw_port in ports:
                if not isinstance(raw_port, int):
                    failure = "probe resource port must be an integer"
                    raise TypeError(failure)
                result = dict(probe(ip, raw_port, r.get("dns_name"), tls=r["kind"] == "web"))
                result.update(
                    phase=phase,
                    resource=r["name"],
                    attempt=attempt + 1,
                    at=datetime.now(UTC).isoformat(),
                    expected=expect,
                    dns_matches=dns_ok,
                )
                connected = result["tcp_connected"]
                if not isinstance(connected, bool):
                    failure = "probe result tcp flag must be boolean"
                    raise TypeError(failure)
                if expect == "allow":
                    result["passed"] = (
                        connected and dns_ok and (r["kind"] != "web" or result["tls_verified"])
                    )
                else:
                    result["passed"] = not connected
                results.append(result)
        if attempt + 1 < attempts:
            time.sleep(interval)
    return results


def main() -> int:
    """Execute the probe plan from the inputs file and report observed outcomes."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--inputs", required=True, type=Path)
    p.add_argument("--expect", choices=["allow", "deny"], required=True)
    p.add_argument(
        "--phase",
        required=True,
        help="e.g. baseline, router-a-down, router-b-down, revoked",
    )
    p.add_argument("--attempts", type=int, default=1)
    p.add_argument("--interval", type=float, default=2)
    p.add_argument("--negative-ip", help="One explicit denied IPv4 address, no CIDRs/ranges")
    p.add_argument("--negative-port", type=int)
    a = p.parse_args()
    c = nb.validate(json.loads(a.inputs.read_text()))
    nb.require(
        1 <= a.attempts <= MAX_ATTEMPTS and 0 <= a.interval <= MAX_INTERVAL_SECONDS,
        "bounded attempts/interval required",
    )
    negative: dict[str, object] | None = None
    if a.negative_ip is not None or a.negative_port is not None:
        nb.require(
            a.expect == "deny" and a.negative_ip and a.negative_port is not None,
            "negative probe needs deny + explicit IP and port",
        )
        ip = ipaddress.IPv4Address(a.negative_ip)
        nb.require(
            not ip.is_multicast and not ip.is_unspecified and 1 <= a.negative_port <= MAX_PORT,
            "invalid negative target",
        )
        negative = {
            "name": "explicit-negative",
            "kind": "ssh",
            "address": str(ip) + "/32",
            "ports": [a.negative_port],
        }
    results = run(c, a.expect, a.phase, a.attempts, a.interval, negative)
    print(
        json.dumps(
            {
                "note": "Probe results only; see runbook for acceptance controls",
                "results": results,
            },
            indent=2,
        )
    )
    return 0 if all(x["passed"] for x in results) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, TypeError, OSError):
        print("BLOCKED: invalid/missing probe inputs", file=sys.stderr)
        sys.exit(2)
