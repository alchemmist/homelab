#!/usr/bin/env python3
"""Compile reviewed mesh DNS records to an isolated CoreDNS runtime directory."""

import argparse
import ipaddress
import re
from pathlib import Path

STANDARD_DNS_PORT = 53


def add_record(entries: dict[str, list[ipaddress.IPv4Address]], value: str) -> None:
    """Append validated IPv4 addresses for a single forward record."""
    name, *record_ips = value.split(",")
    if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", name) or not record_ips:
        msg = "Invalid host record"
        raise ValueError(msg)
    entries.setdefault(name, []).extend(ipaddress.IPv4Address(ip_text) for ip_text in record_ips)


def parse_source(
    lines: list[str],
) -> tuple[dict[str, list[ipaddress.IPv4Address]], list[str], ipaddress.IPv4Address, int]:
    """Validate the complete production source before applying a test bind override."""
    entries: dict[str, list[ipaddress.IPv4Address]] = {}
    locals_: set[str] = set()
    upstreams: list[str] = []
    listener: ipaddress.IPv4Address | None = None
    port: int | None = None
    for line in map(str.strip, lines):
        if (
            not line
            or line.startswith("#")
            or line
            in {
                "conf-dir=/etc/homelab-private-dns.d,*.conf",
                "bind-dynamic",
                "except-interface=lo",
                "no-resolv",
                "no-hosts",
                "domain-needed",
                "bogus-priv",
            }
        ):
            continue
        key, _, value = line.partition("=")
        if key == "server":
            upstreams.append(str(ipaddress.IPv4Address(value)))
        elif key == "listen-address":
            listener = ipaddress.IPv4Address(value)
        elif key == "port":
            port = int(value)
        elif key == "local":
            locals_.add(value.strip("/"))
        elif key == "host-record":
            add_record(entries, value)
        else:
            msg = f"Unsupported mesh DNS directive: {key}"
            raise ValueError(msg)
    if (
        locals_ != set(entries)
        or not entries
        or not listener
        or not listener.is_private
        or port != STANDARD_DNS_PORT
    ):
        msg = "Incomplete mesh source"
        raise ValueError(msg)
    return entries, upstreams, listener, port


def main() -> None:
    """Compile dnsmasq-styled mesh configuration into per-zone CoreDNS files.

    The directive parse is one reviewed chain: every later gate (private
    listener, complete local set, standard port) depends on the exact records
    collected by the earlier branches.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="/etc/homelab-private-dns.conf", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--test-port", type=int)
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir(exist_ok=True)
    lines = args.config.read_text().splitlines()
    for snippet in sorted(Path("/etc/homelab-private-dns.d").glob("*.conf")):
        lines.extend(snippet.read_text().splitlines())
    entries, upstreams, listener, port = parse_source(lines)
    bind = "127.0.0.1" if args.test_port else str(listener)
    port = args.test_port or port
    zones = {n: [f"@ IN A {ip}" for ip in ips] for n, ips in entries.items()}
    for n, ips in entries.items():
        for ip in ips:
            zones.setdefault(ip.reverse_pointer, [f"@ IN PTR {n}."])
    blocks: list[str] = []
    for n, records in zones.items():
        zone = root / (n + ".zone")
        zone.write_text(
            "\n".join(
                [
                    "$TTL 0",
                    "@ IN SOA localhost. hostmaster.localhost. 1 60 60 3600 0",
                    "@ IN NS localhost.",
                    *records,
                    "",
                ]
            )
        )
        blocks.append(f"{n}:{port} {{\n bind {bind}\n file {zone}\n}}")
    forward = (
        "forward . " + " ".join(upstreams)
        if upstreams
        else "template ANY ANY {\n rcode REFUSED\n }"
    )
    blocks.append(
        f".:{port} {{\n bind {bind}\n template IN ANY {{\n match ^[^.]+[.]$\n"
        f" rcode NXDOMAIN\n fallthrough\n }}\n {forward}\n}}"
    )
    blocks.extend(
        f"{suffix}.in-addr.arpa:{port} {{\n bind {bind}\n"
        f" template ANY ANY {{\n rcode NXDOMAIN\n }}\n}}"
        for suffix in ["10", "168.192", *(f"{x}.172" for x in range(16, 32))]
    )
    (root / "Corefile").write_text("\n".join(blocks) + "\n")


if __name__ == "__main__":
    main()
