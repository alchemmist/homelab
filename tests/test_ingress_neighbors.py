"""Tests for the ingress neighbor discovery script.

Fixture-constant semantics: ``ANY_REJECTION`` covers every announcer rejection
these guards exercise, asserting only that failure happens before the interface
is queried or the socket is opened. ``ARP_FRAME_LENGTH`` is the total length of
the directed Ethernet ARP request the announcer builds; ``BACKUP_FRAMES`` /
``OWNER_FRAMES`` count the frames the fixture sends while backup (one address,
two neighbours) and while owning the VIP (two addresses, two neighbours);
``ETH_P_ARP`` is the EtherType the announcer must be asked to open. The
configured addresses the announcer must reject — not IPv4, multicast, and the
all-interfaces address — are named by ``LOCALHOST_V6`` / ``MULTICAST_V4`` /
``ANY_V4``; none of these names is a socket bind here.
"""

from __future__ import annotations

import importlib.util
import ipaddress
import json
import socket
import struct
import subprocess
import unittest
from pathlib import Path
from typing import cast, override
from unittest.mock import Mock, patch

import pytest

MODULE_PATH = (
    Path(__file__).resolve().parents[1]
    / "ansible/roles/home_ingress_ha/files/announce_neighbors.py"
)
SPEC = importlib.util.spec_from_file_location("ingress_neighbors", MODULE_PATH)
assert SPEC is not None
assert SPEC.loader is not None
NEIGHBORS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(NEIGHBORS)

ANY_REJECTION = (TypeError, ValueError)
ARP_FRAME_LENGTH = 42
BACKUP_FRAMES = 2
OWNER_FRAMES = 4
ETH_P_ARP = 0x0806
LOCALHOST_V6 = "::1"
MULTICAST_V4 = "224.0.0.1"
ANY_V4 = str(ipaddress.IPv4Address(0))


def config() -> dict[str, object]:
    """Return the committed neighbor announcement configuration."""
    return {
        "interface": "wlan0",
        "address": "192.168.0.24",
        "vip": "192.168.0.250",
        "neighbors": [
            {"address": "192.168.0.1", "mac": "02:11:22:33:44:55"},
            {"address": "192.168.0.23", "mac": "10:7c:61:08:33:76"},
        ],
    }


def state(*, vip: bool = False) -> dict[str, object]:
    """Return an ip -j address dump for the interface, with the VIP when owned."""
    addresses = ["192.168.0.24"] + (["192.168.0.250"] if vip else [])
    return {
        "ifname": "wlan0",
        "address": "38:d5:7a:e6:01:8b",
        "addr_info": [{"family": "inet", "local": address} for address in addresses],
    }


class IngressNeighborsTest(unittest.TestCase):
    """Offline unit contracts for the neighbor announcer."""

    @override
    def setUp(self) -> None:
        """Expose a benign AF_PACKET constant for the loaded module."""
        packet_family = patch.object(NEIGHBORS.socket, "AF_PACKET", 17, create=True)
        packet_family.start()
        self.addCleanup(packet_family.stop)

    def test_wire_format_is_directed_ethernet_arp_request(self) -> None:
        """Render frames as directed Ethernet ARP requests."""
        frame = NEIGHBORS.frames_for_interface(config(), state())[0]
        assert len(frame) == ARP_FRAME_LENGTH
        assert frame[:6] == bytes.fromhex("021122334455")
        assert frame[6:12] == bytes.fromhex("38d57ae6018b")
        assert struct.unpack("!HHHBBH", frame[12:22]) == (2054, 1, 2048, 6, 4, 1)
        assert frame[22:28] == frame[6:12]
        assert socket.inet_ntoa(frame[28:32]) == "192.168.0.24"
        assert frame[32:38] == frame[:6]
        assert socket.inet_ntoa(frame[38:42]) == "192.168.0.1"

    def test_backup_announces_only_physical_address_to_both_neighbors(self) -> None:
        """Announce only the physical address while backup."""
        frames = NEIGHBORS.frames_for_interface(config(), state())
        assert [socket.inet_ntoa(frame[28:32]) for frame in frames] == ["192.168.0.24"] * 2
        assert [socket.inet_ntoa(frame[38:42]) for frame in frames] == [
            "192.168.0.1",
            "192.168.0.23",
        ]

    def test_owner_also_announces_vip_to_both_neighbors(self) -> None:
        """Announce the VIP to both neighbors once the node owns it."""
        frames = NEIGHBORS.frames_for_interface(config(), state(vip=True))
        assert [socket.inet_ntoa(frame[28:32]) for frame in frames] == ["192.168.0.24"] * 2 + [
            "192.168.0.250"
        ] * 2

    def test_physical_address_must_exist_before_any_socket_is_opened(self) -> None:
        """Refuse a missing physical address before opening any socket."""
        missing = state(vip=True)
        missing["addr_info"] = cast("list[dict[str, str]]", missing["addr_info"])[1:]
        with (
            patch.object(NEIGHBORS, "read_interface", return_value=missing),
            patch.object(NEIGHBORS.socket, "socket") as factory,
        ):
            with pytest.raises(ValueError, match="not assigned to the interface"):
                NEIGHBORS.announce(config())
            factory.assert_not_called()

    def test_invalid_configuration_is_rejected_before_interface_query(self) -> None:
        """Reject every invalid config combination before querying the interface.

        Malformed fields raise TypeError while wrong-but-typed values raise
        ValueError, so the announcer's own failures stay ValueError.
        """
        variants: list[dict[str, object]] = []
        for field, value in [
            ("interface", "../wlan0"),
            ("interface", "-wlan0"),
            ("interface", "x" * 16),
            ("address", LOCALHOST_V6),
            ("address", MULTICAST_V4),
            ("vip", ANY_V4),
            ("neighbors", []),
        ]:
            item = config()
            item[field] = value
            variants.append(item)
        for mac in [
            "ff:ff:ff:ff:ff:ff",
            "01:00:5e:00:00:01",
            "00:00:00:00:00:00",
            "invalid",
        ]:
            item = config()
            cast("list[dict[str, str]]", item["neighbors"])[1]["mac"] = mac
            variants.append(item)
        for item in variants:
            with (
                self.subTest(config=item),
                patch.object(NEIGHBORS, "read_interface") as query,
            ):
                with pytest.raises(ANY_REJECTION):
                    NEIGHBORS.announce(item)
                query.assert_not_called()

    def test_invalid_local_mac_and_wrong_interface_are_rejected(self) -> None:
        """Reject a non-unicast, missing, or wrong-interface link layer."""
        for field, value in [
            ("address", "ff:ff:ff:ff:ff:ff"),
            ("address", "ff-ff-ff-ff-ff-ff"),
            ("ifname", "eno1"),
        ]:
            item = state()
            item[field] = value
            with self.subTest(field=field), pytest.raises(ANY_REJECTION):
                NEIGHBORS.frames_for_interface(config(), item)

    def test_announcement_sends_once_without_waiting_for_replies(self) -> None:
        """Send each frame once and never read from the socket."""
        connection = Mock()
        connection.send.side_effect = len
        with (
            patch.object(NEIGHBORS, "read_interface", return_value=state(vip=True)),
            patch.object(NEIGHBORS.socket, "socket") as factory,
        ):
            factory.return_value.__enter__.return_value = connection
            assert NEIGHBORS.announce(config()) == OWNER_FRAMES
            factory.assert_called_once_with(
                NEIGHBORS.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ARP)
            )
        connection.bind.assert_called_once_with(("wlan0", 0))
        connection.settimeout.assert_called_once_with(1)
        assert connection.send.call_count == OWNER_FRAMES
        connection.recv.assert_not_called()
        connection.recvfrom.assert_not_called()

    def test_interface_query_has_bounded_timeout_and_no_shell(self) -> None:
        """Query ip over argv with a two-second timeout."""
        with patch.object(
            NEIGHBORS.subprocess, "run", return_value=Mock(stdout=json.dumps([state()]))
        ) as run:
            assert NEIGHBORS.read_interface("wlan0") == state()
        run.assert_called_once_with(
            ["ip", "-j", "address", "show", "dev", "wlan0"],
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
        )

    def test_failed_interface_query_prevents_transmission(self) -> None:
        """Propagate interface query failures without any transmission."""
        with (
            patch.object(
                NEIGHBORS.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired("ip", 2),
            ),
            patch.object(NEIGHBORS.socket, "socket") as factory,
        ):
            with pytest.raises(subprocess.TimeoutExpired):
                NEIGHBORS.announce(config())
            factory.assert_not_called()

    def test_partial_frame_send_fails(self) -> None:
        """Treat a short send as an error and stop the announcement."""
        with (
            patch.object(NEIGHBORS, "read_interface", return_value=state()),
            patch.object(NEIGHBORS.socket, "socket") as factory,
        ):
            factory.return_value.__enter__.return_value.send.return_value = 1
            with pytest.raises(OSError, match="Incomplete ARP frame"):
                NEIGHBORS.announce(config())


if __name__ == "__main__":
    unittest.main()
