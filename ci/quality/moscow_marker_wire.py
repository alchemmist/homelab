"""Private HTTP off-state sample with a trusted blog control before and after."""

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
        result = timed_observe()
    except (OSError, ValueError, http.client.HTTPException):
        result = "private-wire-incomplete"
    print(result)
    sys.exit(int(result != "private-off-responses-observed"))
