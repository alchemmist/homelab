"""Private HTTP off-state sample with a trusted blog control before and after."""

import http.client
import socket
import ssl
import sys

# Deliberately no target overrides, public fallback, DNS, proxies or redirects.
PEER = "10.43.141.219"
BLOG = "www.alchemmist.xyz"
MARKER = "ingress-canary-moscow.alchemmist.xyz"
TITLE = b"<title>Personal blog of Anton Grishin</title>"


def sample(host, path, tls, limit):
    with socket.create_connection((PEER, 443 if tls else 80), timeout=5) as raw:
        with (
            ssl.create_default_context().wrap_socket(raw, server_hostname=host)
            if tls
            else raw as conn
        ):
            conn.sendall(
                f"GET {path} HTTP/1.1\r\nHost: {host}\r\nAccept-Encoding: identity\r\nConnection: close\r\n\r\n".encode(
                    "ascii"
                )
            )
            with http.client.HTTPResponse(conn) as response:
                response.begin()
                return response.status, response.read(limit + 1)


def observe(request=sample):
    for index in range(2):
        status, body = request(BLOG, "/", True, 262144)
        if status != 200 or len(body) > 262144 or TITLE not in body:
            return "blog-control-unconfirmed"
        if index == 0:
            for path in ("/ingress-check", "/ingress-check/"):
                if request(MARKER, path, False, 64) != (404, b"404 page not found\n"):
                    return "off-response-unconfirmed"
    return "private-off-responses-observed"


if __name__ == "__main__":
    try:
        result = observe()
    except (OSError, ValueError, http.client.HTTPException):
        result = "private-wire-incomplete"
    print(result)
    sys.exit(int(result != "private-off-responses-observed"))
