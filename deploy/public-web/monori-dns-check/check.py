"""Probe Monori issuer using normal Pod DNS, without any workload hostAliases."""

import http.client
import ipaddress
import json
import signal
import socket
import ssl
import sys

HOST = "auth.socrat.alchemmist.xyz"
BASE = "/application/o/monori/"
HTTP_OK = 200
MAX_BODY_BYTES = 131072


def check(ip: str, path: str) -> bool:
    """Verify one issuer endpoint over direct TLS to a single resolved address."""
    with (
        socket.create_connection((ip, 443), timeout=3) as raw,
        ssl.create_default_context().wrap_socket(raw, server_hostname=HOST) as conn,
    ):
        request = (
            f"GET {path} HTTP/1.1\r\nHost: {HOST}\r\n"
            "Connection: close\r\n"
            "Accept: application/json\r\n\r\n"
        )
        conn.sendall(request.encode("ascii"))
        with http.client.HTTPResponse(conn) as resp:
            resp.begin()
            body = resp.read(MAX_BODY_BYTES + 1)
            if (
                resp.status != HTTP_OK
                or resp.length not in (0, None)
                or len(body) > MAX_BODY_BYTES
                or resp.headers.get_content_type() != "application/json"
            ):
                return False
            doc = json.loads(body)
            if path == BASE + "jwks/":
                return isinstance(doc.get("keys"), list) and bool(doc["keys"])
            issuer = "https://" + HOST + BASE
            return all(
                doc.get(k) == v
                for k, v in {
                    "issuer": issuer,
                    "jwks_uri": issuer + "jwks/",
                    "token_endpoint": "https://" + HOST + "/application/o/token/",
                    "authorization_endpoint": "https://" + HOST + "/application/o/authorize/",
                }.items()
            )


def main() -> int:
    """Probe every resolved issuer address and report a blocking exit status."""
    signal.alarm(40)
    ips = sorted(
        {
            str(ipaddress.ip_address(row[4][0]))
            for row in socket.getaddrinfo(HOST, 443, type=socket.SOCK_STREAM)
        }
    )
    accepted = bool(ips)
    for ip in ips:
        try:
            paths = (BASE + ".well-known/openid-configuration", BASE + "jwks/")
            matched = all(check(ip, probe_path) for probe_path in paths)
            verdict = "verified" if matched else "unconfirmed"
        except (
            OSError,
            ValueError,
            TypeError,
            AttributeError,
            http.client.HTTPException,
        ) as exc:
            matched = False
            verdict = type(exc).__name__
        print(ip, verdict, flush=True)
        accepted &= matched
    return int(not accepted)


if __name__ == "__main__":
    sys.exit(main())
