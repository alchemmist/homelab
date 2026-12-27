"""Private HTTP off-state sample with a trusted blog control before and after.

Only the fixed Service DNS name; no public fallback, proxies or
redirects. Pinned response contract: the trusted blog control must
return its exact status and the marker paths must each return one
exact 404 body. One byte over either limit is read and rejected as
oversized.
"""

import http.client
import ipaddress
import signal
import socket
import ssl
import sys
from collections.abc import Callable
from functools import partial
from typing import Protocol

__all__ = ["socket"]

SERVICE = "traefik-moscow.traefik-moscow.svc.cluster.local."
BLOG = "www.alchemmist.xyz"
MARKER = "ingress-canary-moscow.alchemmist.xyz"
DEFAULT_404 = b"404 page not found\n"
TITLE = b"<title>Personal blog of Anton Grishin</title>"

BLOG_STATUS = 200
OFF_STATUS = 404
BLOG_LIMIT = 262144
MARKER_LIMIT = 64

Response = tuple[int, bytes]


class Probe(Protocol):
    """Callable shape of one bounded HTTP sample."""

    def __call__(self, host: str, path: str, *, tls: bool, limit: int) -> Response:
        """Return (status, body) for one identity-encoded request."""
        ...


def resolve_service(expected: str) -> str:
    """Use the current Kubernetes VIP only as a guard, never a fallback."""
    address = ipaddress.IPv4Address(expected)
    if address not in ipaddress.IPv4Network("10.43.0.0/16"):
        msg = "Not a private Service VIP"
        raise ValueError(msg)
    answers = socket.getaddrinfo(SERVICE, 443, type=socket.SOCK_STREAM)
    peers = {str(row[4][0]) for row in answers}
    if peers != {str(address)}:
        msg = "Unexpected private Service DNS answer"
        raise ValueError(msg)
    return peers.pop()


def sample(peer: str, host: str, path: str, *, tls: bool, limit: int) -> Response:
    """Read one identity-encoded response body under the byte limit."""
    request = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: {host}\r\n"
        "Accept-Encoding: identity\r\n"
        "Connection: close\r\n\r\n"
    )
    with (
        socket.create_connection((peer, 443 if tls else 80), timeout=5) as raw,
        ssl.create_default_context().wrap_socket(raw, server_hostname=host) if tls else raw as conn,
    ):
        conn.sendall(request.encode("ascii"))
        with http.client.HTTPResponse(conn) as response:
            response.begin()
            unframed = "unconfirmed blog framing"
            if host == BLOG and (
                response.headers.get_all("Transfer-Encoding") is not None
                or response.length is None
                or response.headers.get_all("Content-Length") != [str(response.length)]
            ):
                raise ValueError(unframed)
            body = response.read(limit + 1)
            overlong = "incomplete or oversized response"
            if len(body) > limit or response.length not in (0, None):
                raise ValueError(overlong)
            unreadable = "unconfirmed marker framing"
            if (
                host == MARKER
                and response.status == OFF_STATUS
                and (
                    response.headers.get_all("Transfer-Encoding") is not None
                    or response.headers.get_all("Content-Length") != [str(len(DEFAULT_404))]
                )
            ):
                raise ValueError(unreadable)
            return response.status, body


def observe(request: Probe) -> str:
    """Confirm both marker 404 samples between two trusted blog controls."""

    def blog_ok() -> bool:
        status, body = request(BLOG, "/", tls=True, limit=BLOG_LIMIT)
        return status == BLOG_STATUS and len(body) <= BLOG_LIMIT and TITLE in body

    if not blog_ok():
        return "blog-control-unconfirmed"
    markers = [
        request(MARKER, path, tls=False, limit=MARKER_LIMIT)
        for path in ("/ingress-check", "/ingress-check/")
    ]
    off = all(reply == (OFF_STATUS, DEFAULT_404) for reply in markers)
    if not blog_ok():
        return "blog-control-unconfirmed" if off else "off-response-and-blog-control-unconfirmed"
    return "private-off-responses-observed" if off else "off-response-unconfirmed"


def verified_cycle(expected: str) -> str:
    """Bind both controls and both marker requests to the same checked answer."""
    return observe(partial(sample, resolve_service(expected)))


def timed_observe(check: Callable[[], object], seconds: float = 24) -> object:
    """Run one bounded observation window on the standalone probe timer.

    The standalone POSIX probe runs in its own main thread, so a
    periodic sender cannot reset this deadline, including during TLS
    and header parsing.
    """

    def expired(_signum: int, _frame: object) -> None:
        deadline = "private controller deadline"
        raise TimeoutError(deadline)

    if signal.getitimer(signal.ITIMER_REAL) != (0.0, 0.0):
        stale_timer = "standalone probe requires an unused process timer"
        raise ValueError(stale_timer)
    handler = signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, seconds)
        return check()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, handler)


if __name__ == "__main__":
    try:
        _, expected_vip = sys.argv
        result = timed_observe(partial(verified_cycle, expected_vip))
    except (OSError, ValueError, http.client.HTTPException):
        result = "private-wire-incomplete"
    sys.stdout.write(f"{result}\n")
    sys.exit(int(result != "private-off-responses-observed"))
