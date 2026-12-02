"""Private HTTP off-state sample with a trusted blog control before and after."""

import hashlib
import http.client
import signal
import socket
import ssl
import sys

# Deliberately no target overrides, public fallback, DNS, proxies or redirects.
PEER = "10.43.141.219"
BLOG = "www.alchemmist.xyz"
MARKER = "ingress-canary-moscow.alchemmist.xyz"
DEFAULT_404 = b"404 page not found\n"
TITLE = b"<title>Personal blog of Anton Grishin</title>"


def sample(host, path, tls, limit, method="GET"):
    with socket.create_connection((PEER, 443 if tls else 80), timeout=5) as raw:
        with (
            ssl.create_default_context().wrap_socket(raw, server_hostname=host)
            if tls
            else raw as conn
        ):
            conn.sendall(
                f"{method} {path} HTTP/1.1\r\nHost: {host}\r\nAccept-Encoding: identity\r\nConnection: close\r\n\r\n".encode(
                    "ascii"
                )
            )
            with http.client.HTTPResponse(conn) as response:
                response.begin()
                body = response.read(limit + 1)
                if len(body) > limit or response.length not in (0, None):
                    raise ValueError("incomplete or oversized response")
                if (
                    host == MARKER
                    and response.status == 404
                    and (
                        response.headers.get_all("Transfer-Encoding") is not None
                        or response.headers.get_all("Content-Length") != [str(len(DEFAULT_404))]
                    )
                ):
                    raise ValueError("unconfirmed marker framing")
                if host == MARKER and path == "/ingress-check" and response.status == 200 and (
                    response.headers.get_all("Cache-Control") != ["no-store"]
                    or response.headers.get_all("Content-Length") != [str(len(body))]
                ):
                    raise ValueError("unconfirmed marker headers")
                return response.status, body


def observe(request=sample):
    off = True
    for index in range(2):
        status, body = request(BLOG, "/", True, 262144)
        if status != 200 or len(body) > 262144 or TITLE not in body:
            if not off:
                return "off-response-and-blog-control-unconfirmed"
            return "blog-control-unconfirmed"
        if index == 0:
            for path in ("/ingress-check", "/ingress-check/"):
                if request(MARKER, path, False, 64) != (404, DEFAULT_404):
                    off = False
    return "private-off-responses-observed" if off else "off-response-unconfirmed"


def active():
    for phase in range(2):
        status, body = sample(BLOG, "/", True, 262144)
        if status != 200 or TITLE not in body:
            return "blog-control-unconfirmed"
        if phase == 0:
            if sample(MARKER, "/ingress-check", False, 64) != (200, b"moscow-ingress-canary-v1\n"):
                return "private-active-unconfirmed"
            for host, path, method in (
                (MARKER, "/ingress-check/", "GET"),
                (MARKER, "/ingress-check", "POST"),
                ("not-marker.invalid", "/ingress-check", "GET"),
                (MARKER, "/.well-known/acme-challenge/absent", "GET"),
            ):
                if sample(host, path, False, 64, method) != (404, DEFAULT_404):
                    return "negative-control-unconfirmed"
    return "private-active-responses-observed"


def solver():
    path = "/.well-known/acme-challenge/fixture-only-moscow-wire"
    if observe() != "private-off-responses-observed":
        return "off-control-unconfirmed"
    for host, suffix, method, expected in (
        (MARKER, "", "GET", (200, b"fixture-only-moscow-wire.not-an-acme-account")),
        (MARKER, "x", "GET", (404, DEFAULT_404)),
        (MARKER, "/", "GET", (404, DEFAULT_404)),
        (MARKER, "", "POST", (404, DEFAULT_404)),
        ("not-marker.invalid", "", "GET", (404, DEFAULT_404)),
    ):
        if sample(host, path + suffix, False, 128, method) != expected:
            return "solver-wire-unconfirmed"
    return "private-solver-wire-observed"


def vpn_tls():
    # No client profile, application bytes, private WebSocket path or auth.
    if observe() != "private-off-responses-observed":
        return "off-control-unconfirmed"
    with socket.create_connection((PEER, 443), timeout=5) as raw:
        with ssl.create_default_context().wrap_socket(raw, server_hostname="vpn.alchemmist.xyz") as conn:
            digest = hashlib.sha256(conn.getpeercert(binary_form=True)).hexdigest()
    if observe() != "private-off-responses-observed":
        return "off-control-unconfirmed"
    print("vpn-public-leaf-sha256=" + digest)
    return "private-vpn-tls-observed"


def timed_observe(check=observe, seconds=24):
    # Standalone POSIX probe runs in its own main thread. A periodic sender
    # cannot reset this deadline, including during TLS and header parsing.
    def expired(_signum, _frame):
        raise TimeoutError("private controller deadline")

    handler = signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, seconds)
        return check()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, handler)


if __name__ == "__main__":
    try:
        checks = {(): observe, ("active",): active, ("solver",): solver, ("vpn-tls",): vpn_tls}
        result = timed_observe(checks[tuple(sys.argv[1:])])
    except (OSError, ValueError, http.client.HTTPException):
        result = "private-wire-incomplete"
    print(result)
    sys.exit(int(result not in ("private-off-responses-observed", "private-active-responses-observed", "private-solver-wire-observed", "private-vpn-tls-observed")))
