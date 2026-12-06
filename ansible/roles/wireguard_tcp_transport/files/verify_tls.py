"""Verify TLS and authentication behavior of the WireGuard transport endpoint."""

import socket
import ssl
import struct
import sys

REPLY_HEADER_BYTES = 4


def connect(host: str, port: int, context: ssl.SSLContext, name: str) -> ssl.SSLSocket:
    """Open one verified TLS connection to the transport endpoint."""
    return context.wrap_socket(
        socket.create_connection((host, port), timeout=5), server_hostname=name
    )


def require_rejection(host: str, port: int, context: ssl.SSLContext, name: str) -> None:
    """Require that one untrusted TLS attempt is rejected by the endpoint."""
    try:
        with connect(host, port, context, name):
            message = "Untrusted TLS connection unexpectedly succeeded"
            raise RuntimeError(message)
    except ssl.SSLCertVerificationError:
        pass


def main() -> None:
    """Verify TLS trust and explicit auth rejection on the live endpoint."""
    host, port_text, certificate, username = sys.argv[1:]
    port = int(port_text)
    name = "wg-transport.socrat.internal"
    trusted = ssl.create_default_context(cafile=certificate)
    require_rejection(host, port, ssl.create_default_context(), name)
    require_rejection(host, port, trusted, "invalid.test")
    user = username.encode()
    password = b"intentionally-invalid"
    auth = bytes([len(user)]) + user + bytes([len(password)]) + password
    feature = b"\x01" + struct.pack("!H", len(auth)) + auth
    for request in (b"\x01\x81\x00\x00", b"\x01\x81" + struct.pack("!H", len(feature)) + feature):
        with connect(host, port, trusted, name) as connection:
            connection.sendall(request)
            reply = b""
            while len(reply) < REPLY_HEADER_BYTES:
                chunk = connection.recv(REPLY_HEADER_BYTES - len(reply))
                if not chunk:
                    break
                reply += chunk
            if reply != b"\x01\x02\x00\x00":
                message = "Relay did not explicitly reject invalid authentication"
                raise RuntimeError(message)
    print("TLS trust, hostname verification and relay authentication verified")


if __name__ == "__main__":
    main()
