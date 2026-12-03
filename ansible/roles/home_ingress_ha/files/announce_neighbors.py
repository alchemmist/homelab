"""Announce a virtual IP to neighbor hosts via ARP for ingress HA."""

from __future__ import annotations

import argparse
import ipaddress
import json
import re
import socket
import struct
import subprocess
from pathlib import Path
from typing import Final, TypedDict, cast

# Ethernet protocol number carrying ARP frames.
ETH_P_ARP = 0x0806
# Linux-only `socket.AF_PACKET`. The literal lets this file be type-checked on a
# non-Linux control machine; the guard in `announce` reads the real attribute at
# runtime through the socket module, so a host without packet sockets fails the
# announcement closed instead of opening a raw socket under a guessed number.
AF_PACKET: Final = 17
# Seconds the `ip address` query and each socket send may take.
INTERFACE_TIMEOUT = 2
SOCKET_TIMEOUT = 1
# Byte offsets and total length of the directed Ethernet ARP request this builds.
MAC_LENGTH = 6
ETHER_TYPE_OFFSET = 12
ETHER_TYPE_LENGTH = 2
ARP_HARDWARE_LENGTH = 6
ARP_PROTOCOL_LENGTH = 4
ARP_FRAME_LENGTH = 42
# ARP header fields for a IPv4 over Ethernet request.
ARP_HARDWARE_ETHERNET = 1
ARP_PROTOCOL_IPV4 = 0x0800
ARP_OP_REQUEST = 1
# Interface names `ip link` accepts: 15 characters of letters, digits and _ . -
INTERFACE_PATTERN = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}"
MAC_PATTERN = r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}"
# Broadcast IPv4 address, excluded from the accepted VIP and neighbor addresses.
BOGUS_BROADCAST = "255.255.255.255"
# Exactly the configuration fields the announcer accepts, and each neighbor's.
CONFIG_FIELDS = frozenset({"interface", "address", "vip", "neighbors"})
NEIGHBOR_FIELDS = frozenset({"address", "mac"})
# Address families `ip -j address` reports for a Linux interface record.
IPV4_FAMILY = "inet"


class Neighbor(TypedDict):
    """One validated neighbor to announce to."""

    address: str
    # Link-layer text as configured; validated by `mac_bytes`, passed through as-is.
    mac: str


class Config(TypedDict):
    """A validated announcer configuration."""

    interface: str
    address: str
    vip: str
    neighbors: list[Neighbor]


# One `ip -j address show` record, whose shape is whatever that command emitted.
InterfaceRecord = dict[str, object]


def ipv4(value: object) -> str:
    """Return the canonical dotted form of a unicast IPv4 address."""
    if not isinstance(value, str):
        msg = "Expected an IPv4 address string"
        raise TypeError(msg)
    address = ipaddress.IPv4Address(value)
    if (
        address.is_multicast
        or address.is_unspecified
        or address.is_loopback
        or str(address) == BOGUS_BROADCAST
    ):
        msg = "Expected a unicast IPv4 address"
        raise ValueError(msg)
    return str(address)


def mac_bytes(value: object) -> bytes:
    """Return the six link-layer bytes of a nonzero unicast MAC address."""
    if not isinstance(value, str) or not re.fullmatch(MAC_PATTERN, value):
        msg = "Invalid MAC address"
        raise TypeError(msg)
    result = bytes.fromhex(value.replace(":", ""))
    if result[0] & 1 or result == bytes(MAC_LENGTH):
        msg = "Expected a nonzero unicast MAC address"
        raise ValueError(msg)
    return result


def validate_config(config: object) -> Config:
    """Return the announcer configuration, rejecting anything it would not use."""
    if not isinstance(config, dict) or frozenset(config) != CONFIG_FIELDS:
        msg = "Invalid configuration fields"
        raise ValueError(msg)
    source = cast("dict[str, object]", config)
    interface = source["interface"]
    if not isinstance(interface, str) or not re.fullmatch(INTERFACE_PATTERN, interface):
        msg = "Invalid interface name"
        raise ValueError(msg)
    result: Config = {
        "interface": interface,
        "address": ipv4(source["address"]),
        "vip": ipv4(source["vip"]),
        "neighbors": [],
    }
    if result["address"] == result["vip"]:
        msg = "Physical address and VIP must differ"
        raise ValueError(msg)
    neighbors = source["neighbors"]
    if not isinstance(neighbors, list) or not neighbors:
        msg = "Expected a nonempty neighbor list"
        raise ValueError(msg)
    for neighbor in neighbors:
        if not isinstance(neighbor, dict) or frozenset(neighbor) != NEIGHBOR_FIELDS:
            msg = "Invalid neighbor fields"
            raise ValueError(msg)
        entry = cast("dict[str, object]", neighbor)
        address = ipv4(entry["address"])
        if address in (result["address"], result["vip"]):
            msg = "Neighbor address must differ from local addresses"
            raise ValueError(msg)
        mac_bytes(entry["mac"])
        mac = cast("str", entry["mac"])
        result["neighbors"].append({"address": address, "mac": mac})
    return result


def read_interface(interface: str) -> InterfaceRecord:
    """Document the read interface operation."""
    output = subprocess.run(
        ["ip", "-j", "address", "show", "dev", interface],
        check=True,
        capture_output=True,
        text=True,
        timeout=INTERFACE_TIMEOUT,
    )
    records = cast("list[InterfaceRecord]", json.loads(output.stdout))
    if len(records) != 1 or records[0].get("ifname") != interface:
        msg = "Expected exactly the configured interface"
        raise ValueError(msg)
    return records[0]


def arp_request(
    source_mac: str,
    source_address: str,
    target_mac: str,
    target_address: str,
) -> bytes:
    """Build the directed Ethernet ARP request announcing one local address."""
    sender = mac_bytes(source_mac)
    target = mac_bytes(target_mac)
    return (
        target
        + sender
        + struct.pack("!H", ETH_P_ARP)
        + struct.pack(
            "!HHBBH",
            ARP_HARDWARE_ETHERNET,
            ARP_PROTOCOL_IPV4,
            ARP_HARDWARE_LENGTH,
            ARP_PROTOCOL_LENGTH,
            ARP_OP_REQUEST,
        )
        + sender
        + socket.inet_aton(ipv4(source_address))
        + target
        + socket.inet_aton(ipv4(target_address))
    )


def frames_for_interface(config: object, state: object) -> list[bytes]:
    """Build the announcement frames the interface state justifies."""
    checked = validate_config(config)
    record = cast("InterfaceRecord", state)
    if record.get("ifname") != checked["interface"]:
        msg = "Interface does not match configuration"
        raise ValueError(msg)
    link_address = record.get("address")
    mac_bytes(link_address)
    entries = cast("list[InterfaceRecord]", record.get("addr_info", []))
    assigned = {
        str(entry["local"])
        for entry in entries
        if entry.get("family") == IPV4_FAMILY and "local" in entry
    }
    if checked["address"] not in assigned:
        msg = "Physical address is not assigned to the interface"
        raise ValueError(msg)
    sources = [checked["address"]]
    if checked["vip"] in assigned:
        sources.append(checked["vip"])
    local_mac = cast("str", link_address)
    return [
        arp_request(local_mac, source, neighbor["mac"], neighbor["address"])
        for source in sources
        for neighbor in checked["neighbors"]
    ]


def announce(config: object) -> int:
    """Send each justified ARP request once and report how many frames went out."""
    checked = validate_config(config)
    frames = frames_for_interface(checked, read_interface(checked["interface"]))
    # Fail closed unless the compiled constant matches the running socket module.
    if getattr(socket, "AF_PACKET", None) != AF_PACKET:
        msg = "Packet socket family does not match the running socket module"
        raise ValueError(msg)
    family = cast("socket.AddressFamily", AF_PACKET)
    with socket.socket(family, socket.SOCK_RAW, socket.htons(ETH_P_ARP)) as connection:
        connection.settimeout(SOCKET_TIMEOUT)
        connection.bind((checked["interface"], 0))
        for frame in frames:
            if connection.send(frame) != len(frame):
                msg = "Incomplete ARP frame transmission"
                raise OSError(msg)
    return len(frames)


def main() -> None:
    """Read the announcer configuration and announce to every neighbor once."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    with Path(args.config).open(encoding="utf-8") as stream:
        announce(json.load(stream))


if __name__ == "__main__":
    main()
