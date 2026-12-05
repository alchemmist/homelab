#!/usr/bin/env python3
"""Bounded independent relay payload / STUN tests, no NetBird enrollment.

Run on socrat-0. Uses the existing private relay key only in memory to mint a
60-second auth token. Two transient raw relay sessions exchange a random nonce
across the two TLS entrances, then close. Creates no management peers/setupkeys,
no WireGuard interfaces/routes or grants. STUN failure is reported, not hidden.
This does NOT certify a usable VPN and does not replace management readiness.
"""

import base64
import hashlib
import hmac
import json
import os
import socket
import ssl
import struct
import time
from pathlib import Path

import yaml

HOST = "netbird.socrat.alchemmist.xyz"
ENTRANCES = ["109.173.40.247", "109.120.141.60"]
HANDSHAKE_MAX_BYTES = 32768
WS_FRAME_HEADER_BYTES = 2
WS_PAYLOAD_16BIT = 126
WS_PAYLOAD_64BIT = 127
RELAY_FRAME_MAX_BYTES = 16384
WS_OPCODE_CLOSE = 8
WS_OPCODE_PING = 9
WS_OPCODE_PONG = 10
WS_OPCODE_BINARY = 2
STUN_MIN_RESPONSE_BYTES = 20
STUN_MAGIC_COOKIE = 0x2112A442


class WS:
    """Client for the NetBird WebSocket management API."""

    def __init__(self, address: str) -> None:
        """Initialize the secure WebSocket connection."""
        self.s = ssl.create_default_context().wrap_socket(
            socket.create_connection((address, 443), timeout=10), server_hostname=HOST
        )
        self.s.settimeout(10)
        self.buffer = b""
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall(
            (
                "GET /relay HTTP/1.1\r\nHost: "
                + HOST
                + "\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                "Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: " + key + "\r\n\r\n"
            ).encode()
        )
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self.s.recv(4096)
            if not chunk:
                msg = "closed handshake"
                raise ValueError(msg)
            data += chunk
            if len(data) > HANDSHAKE_MAX_BYTES:
                msg = "oversized handshake"
                raise ValueError(msg)
        headers, self.buffer = data.split(b"\r\n\r\n", 1)
        if not headers.startswith(b"HTTP/1.1 101"):
            msg = "relay upgrade rejected"
            raise ValueError(msg)
        expected = base64.b64encode(
            hashlib.sha1(
                (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode(), usedforsecurity=False
            ).digest()
        )
        if expected.lower() not in headers.lower():
            msg = "wrong WS accept"
            raise ValueError(msg)

    def send(self, data: bytes, opcode: int = 2) -> None:
        """Send a masked WebSocket frame on the raw socket."""
        n = len(data)
        mask = os.urandom(4)
        head = (
            bytes([0x80 | opcode, 0x80 | n])
            if n < WS_PAYLOAD_16BIT
            else bytes([0x80 | opcode, 0xFE]) + struct.pack("!H", n)
        )
        self.s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def read(self, n: int) -> bytes:
        """Buffer exactly n bytes from the socket."""
        while len(self.buffer) < n:
            data = self.s.recv(4096)
            if not data:
                msg = "relay session closed"
                raise ValueError(msg)
            self.buffer += data
        data, self.buffer = self.buffer[:n], self.buffer[n:]
        return data

    def receive(self) -> bytes:
        """Read one WebSocket frame, unmasking its payload."""
        for _ in range(8):
            head = self.read(WS_FRAME_HEADER_BYTES)
            opcode = head[0] & 15
            n = head[1] & 127
            if n == WS_PAYLOAD_16BIT:
                n = struct.unpack("!H", self.read(WS_FRAME_HEADER_BYTES))[0]
            if n == WS_PAYLOAD_64BIT:
                n = struct.unpack("!Q", self.read(8))[0]
            if n > RELAY_FRAME_MAX_BYTES:
                msg = "oversized relay frame"
                raise ValueError(msg)
            data = self.read(n)
            if opcode == WS_OPCODE_PING:
                self.send(data, WS_OPCODE_PONG)
                continue
            if opcode != WS_OPCODE_BINARY:
                msg = "unexpected relay frame"
                raise ValueError(msg)
            return data
        msg = "no relay payload"
        raise ValueError(msg)

    def close(self) -> None:
        """Send a close frame and shut the socket down."""
        try:
            self.send(b"", WS_OPCODE_CLOSE)
        finally:
            self.s.close()


def main() -> None:
    """Certify only the in-memory relay/STUN transport facts for both entrances."""
    os.umask(0o077)
    config = yaml.safe_load(
        (Path.home() / ".local/state/netbird-internal-stage/config.yaml").read_text()
    )
    secret = hashlib.sha256(config["server"]["authSecret"].encode()).digest()
    payload = str(int(time.time()) + 60).encode()
    token = b"\x01" + hmac.new(secret, payload, hashlib.sha256).digest() + payload
    ids = [b"sha-" + hashlib.sha256(os.urandom(32)).digest() for _ in range(2)]
    sessions = []
    relay_report: dict[str, object] = {}
    stun_report: dict[str, object] = {}
    result: dict[str, object] = {
        "management_enrollment": False,
        "trusted_TLS": True,
        "relay": relay_report,
        "stun": stun_report,
    }
    try:
        for address, identity in zip(ENTRANCES, ids, strict=True):
            ws = WS(address)
            sessions.append(ws)
            ws.send(b"\x01\x06\x21\x12\xa4\x42" + identity + token)
            response = ws.receive()
            if response[:2] != b"\x01\x07":
                msg = "relay auth response mismatch"
                raise ValueError(msg)
        nonce = os.urandom(32)
        for source, destination in [(0, 1), (1, 0)]:
            sessions[source].send(b"\x01\x03" + ids[destination] + nonce)
            actual = sessions[destination].receive()
            if actual != b"\x01\x03" + ids[source] + nonce:
                msg = "relay payload mismatch"
                raise ValueError(msg)
        relay_report.update(
            {
                "both_entrances_authenticated": True,
                "bidirectional_cross_entrance_payload": True,
                "transient_sessions_closed": True,
            }
        )
    finally:
        for ws in sessions:
            ws.close()
    for address in ENTRANCES:
        transaction = os.urandom(12)
        packet = struct.pack("!HHI", 1, 0, 0x2112A442) + transaction
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(3)
            s.sendto(packet, (address, 3478))
            try:
                response, _ = s.recvfrom(2048)
                ok = (
                    len(response) >= STUN_MIN_RESPONSE_BYTES
                    and response[:WS_FRAME_HEADER_BYTES] == b"\x01\x01"
                    and response[4:STUN_MIN_RESPONSE_BYTES] == packet[4:STUN_MIN_RESPONSE_BYTES]
                )
                stun_report[address] = "binding-response-valid" if ok else "invalid-response"
            except (TimeoutError, OSError):
                stun_report[address] = "not-available"
    result["usable_VPN_accepted"] = False
    print(json.dumps(result, indent=2))
    path = Path.home() / ".local/state/netbird-internal-stage/journal/stage4-transport-check.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(result, f)


if __name__ == "__main__":
    try:
        main()
    except (
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        OSError,
        yaml.YAMLError,
    ) as exc:
        print(
            "BLOCKED: transport check stopped: "
            + type(exc).__name__
            + "; inspect implementation, never blindly retry"
        )
        raise SystemExit(2) from exc
