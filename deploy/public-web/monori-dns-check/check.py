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


def check(ip, path):
    with (
        socket.create_connection((ip, 443), timeout=3) as raw,
        ssl.create_default_context().wrap_socket(raw, server_hostname=HOST) as conn,
    ):
        conn.sendall(
            f"GET {path} HTTP/1.1\r\nHost: {HOST}\r\nConnection: close\r\nAccept: application/json\r\n\r\n".encode(
                "ascii"
            )
        )
        with http.client.HTTPResponse(conn) as resp:
            resp.begin()
            body = resp.read(131073)
            if (
                resp.status != 200
                or resp.length not in (0, None)
                or len(body) > 131072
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
                    "authorization_endpoint": "https://"
                    + HOST
                    + "/application/o/authorize/",
                }.items()
            )


def main():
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
            matched = all(
                check(ip, p)
                for p in (BASE + ".well-known/openid-configuration", BASE + "jwks/")
            )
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
