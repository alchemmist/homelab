"""Bounded anonymous TLS routing diagnostics. No credentials, body or retry."""

import http.client
import json
import socket
import ssl
import sys
import time
from typing import override

HOST = "harbor.socrat.alchemmist.xyz"
sys.stdout.write(
    json.dumps(
        {
            "dns_addresses": sorted(
                {x[4][0] for x in socket.getaddrinfo(HOST, 443, type=socket.SOCK_STREAM)}
            )
        }
    )
    + "\n"
)


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """TLS connection pinned to one reviewed address instead of DNS routing."""

    def __init__(self, host: str, ip: str) -> None:
        """Pin the probe to one reviewed address with a verified TLS context."""
        super().__init__(host, 443, timeout=6)
        self.ip = ip
        self.tls = ssl.create_default_context()

    @override
    def connect(self) -> None:
        """Dial the pinned address and finish the verified TLS handshake."""
        sock = socket.create_connection((self.ip, 443), self.timeout)
        self.sock = self.tls.wrap_socket(sock, server_hostname=self.host)


for ip in ("109.173.40.247", "109.120.141.60"):
    c: http.client.HTTPSConnection = PinnedHTTPSConnection(HOST, ip)
    start = time.monotonic()
    try:
        c.request("GET", "/v2/")
        with c.getresponse() as response:
            sys.stdout.write(
                json.dumps(
                    {
                        "ip": ip,
                        "status": response.status,
                        "tls_verified": True,
                        "seconds": round(time.monotonic() - start, 3),
                    }
                )
                + "\n"
            )
    except Exception as error:
        sys.stdout.write(
            json.dumps(
                {
                    "ip": ip,
                    "error_type": type(error).__name__,
                    "seconds": round(time.monotonic() - start, 3),
                }
            )
            + "\n"
        )
    finally:
        c.close()
