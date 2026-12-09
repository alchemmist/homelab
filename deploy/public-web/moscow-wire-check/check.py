"""Private HTTP off-state sample with a trusted blog control before and after.

Deliberately no target overrides, public fallback, DNS, proxies or
redirects: everything talks to the fixed private peer or the fixed
blog control origin.
"""

from __future__ import annotations

import hashlib
import http.client
import signal
import socket
import ssl
import sys
from typing import TYPE_CHECKING, Final, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import FrameType

PEER = "10.43.141.219"
BLOG = "www.alchemmist.xyz"
MARKER = "ingress-canary-moscow.alchemmist.xyz"
DEFAULT_404 = b"404 page not found\n"
TITLE = b"<title>Personal blog of Anton Grishin</title>"

HTTP_OK: Final = 200
HTTP_NOT_FOUND: Final = 404

HTTPS_PORT: Final = 443
HTTP_PORT: Final = 80
CONNECT_TIMEOUT_SECONDS: Final = 5
BLOG_BODY_LIMIT: Final = 262_144
MARKER_BODY_LIMIT: Final = 64
SOLVER_BODY_LIMIT: Final = 128
SAMPLE_ROUNDS: Final = 2
CONTROL_DEADLINE_SECONDS: Final = 24

GET: Final = "GET"
POST: Final = "POST"

CANARY_BODY: Final = b"moscow-ingress-canary-v1\n"
SOLVER_BODY: Final = b"fixture-only-moscow-wire.not-an-acme-account"

CHECK_PATH = "/ingress-check"
CHECK_PATH_SLASH = "/ingress-check/"
ABSENT_SOLVER_PATH = "/.well-known/acme-challenge/absent"
FIXTURE_SOLVER_PATH = "/.well-known/acme-challenge/fixture-only-moscow-wire"
NOT_MARKER = "not-marker.invalid"
VPN_HOST = "vpn.alchemmist.xyz"

OFF_OBSERVED: Final = "private-off-responses-observed"
ACTIVE_OBSERVED: Final = "private-active-responses-observed"
SOLVER_OBSERVED: Final = "private-solver-wire-observed"
VPN_TLS_OBSERVED: Final = "private-vpn-tls-observed"
BLOG_UNCONFIRMED: Final = "blog-control-unconfirmed"
OFF_UNCONFIRMED: Final = "off-response-unconfirmed"
OFF_AND_BLOG_UNCONFIRMED: Final = "off-response-and-blog-control-unconfirmed"
ACTIVE_UNCONFIRMED: Final = "private-active-unconfirmed"
NEGATIVE_UNCONFIRMED: Final = "negative-control-unconfirmed"
OFF_CONTROL_UNCONFIRMED: Final = "off-control-unconfirmed"
SOLVER_UNCONFIRMED: Final = "solver-wire-unconfirmed"
INCOMPLETE: Final = "private-wire-incomplete"

VERDICTS_OK: Final = frozenset({OFF_OBSERVED, ACTIVE_OBSERVED, SOLVER_OBSERVED, VPN_TLS_OBSERVED})

Verdict = str
Sample = tuple[int, bytes]


class Sampler(Protocol):
    """One request over the reviewed transport; mirrors `sample` exactly.

    Declared keyword-only on `tls` so an injected sampler cannot silently select
    plaintext by passing the flag positionally.
    """

    def __call__(
        self,
        host: str,
        path: str,
        *,
        tls: bool,
        limit: int,
        method: str = GET,
    ) -> Sample:
        """Return the status and body of exactly one response."""
        ...


INCOMPLETE_RESPONSE = "incomplete or oversized response"
UNCONFIRMED_FRAMING = "unconfirmed marker framing"
UNCONFIRMED_HEADERS = "unconfirmed marker headers"
PROBE_DEADLINE = "private controller deadline"
NO_PRESENTED_LEAF = "no public leaf presented"


class WireRejectedError(ValueError):
    """Sample is unconfirmed; response bytes stay out of the diagnostic."""


def sample(
    host: str,
    path: str,
    *,
    tls: bool,
    limit: int,
    method: str = GET,
) -> Sample:
    """Read exactly one response from the peer, refusing oversized or framed bodies.

    Every bound is measured before the body is trusted: an over-long response
    fails closed whether or not it happens to parse, and the marker routes must
    frame their answer the way the reviewed ingress config promises. With
    tls=False the raw socket is reused, so the same object is entered and
    closed twice, exactly as the nested form did.
    """
    with socket.create_connection(
        (PEER, HTTPS_PORT if tls else HTTP_PORT), timeout=CONNECT_TIMEOUT_SECONDS
    ) as raw:
        conn = ssl.create_default_context().wrap_socket(raw, server_hostname=host) if tls else raw
        with raw, conn:
            conn.sendall(
                f"{method} {path} HTTP/1.1\r\n"
                f"Host: {host}\r\n"
                "Accept-Encoding: identity\r\n"
                "Connection: close\r\n\r\n".encode("ascii")
            )
            with http.client.HTTPResponse(conn) as response:
                response.begin()
                body = response.read(limit + 1)
                if len(body) > limit or response.length not in (0, None):
                    raise WireRejectedError(INCOMPLETE_RESPONSE)
                if (
                    host == MARKER
                    and response.status == HTTP_NOT_FOUND
                    and (
                        response.headers.get_all("Transfer-Encoding") is not None
                        or response.headers.get_all("Content-Length") != [str(len(DEFAULT_404))]
                    )
                ):
                    raise WireRejectedError(UNCONFIRMED_FRAMING)
                if (
                    host == MARKER
                    and path == CHECK_PATH
                    and response.status == HTTP_OK
                    and (
                        response.headers.get_all("Cache-Control") != ["no-store"]
                        or response.headers.get_all("Content-Length") != [str(len(body))]
                    )
                ):
                    raise WireRejectedError(UNCONFIRMED_HEADERS)
                return response.status, body


def observe(request: Sampler = sample) -> Verdict:
    """Confirm the private controller answers off-state, with the blog as witness.

    The blog control runs first on every round, so a control that has stopped
    answering can never be reported as a confirmed off-state response.
    """
    off = True
    for index in range(SAMPLE_ROUNDS):
        status, body = request(BLOG, "/", tls=True, limit=BLOG_BODY_LIMIT, method=GET)
        if status != HTTP_OK or len(body) > BLOG_BODY_LIMIT or TITLE not in body:
            if not off:
                return OFF_AND_BLOG_UNCONFIRMED
            return BLOG_UNCONFIRMED
        if index == 0:
            for path in (CHECK_PATH, CHECK_PATH_SLASH):
                if request(MARKER, path, tls=False, limit=MARKER_BODY_LIMIT, method=GET) != (
                    HTTP_NOT_FOUND,
                    DEFAULT_404,
                ):
                    off = False
    return OFF_OBSERVED if off else OFF_UNCONFIRMED


def active() -> Verdict:
    """Confirm the canary serves and that every neighbouring route stays closed."""
    for phase in range(SAMPLE_ROUNDS):
        status, body = sample(BLOG, "/", tls=True, limit=BLOG_BODY_LIMIT, method=GET)
        if status != HTTP_OK or TITLE not in body:
            return BLOG_UNCONFIRMED
        if phase == 0:
            if sample(MARKER, CHECK_PATH, tls=False, limit=MARKER_BODY_LIMIT, method=GET) != (
                HTTP_OK,
                CANARY_BODY,
            ):
                return ACTIVE_UNCONFIRMED
            for host, path, method in (
                (MARKER, CHECK_PATH_SLASH, GET),
                (MARKER, CHECK_PATH, POST),
                (NOT_MARKER, CHECK_PATH, GET),
                (MARKER, ABSENT_SOLVER_PATH, GET),
            ):
                if sample(host, path, tls=False, limit=MARKER_BODY_LIMIT, method=method) != (
                    HTTP_NOT_FOUND,
                    DEFAULT_404,
                ):
                    return NEGATIVE_UNCONFIRMED
    return ACTIVE_OBSERVED


def solver() -> Verdict:
    """Confirm the solver answers one reviewed token path and nothing else."""
    if observe() != OFF_OBSERVED:
        return OFF_CONTROL_UNCONFIRMED
    for host, suffix, method, expected in (
        (MARKER, "", GET, (HTTP_OK, SOLVER_BODY)),
        (MARKER, "x", GET, (HTTP_NOT_FOUND, DEFAULT_404)),
        (MARKER, "/", GET, (HTTP_NOT_FOUND, DEFAULT_404)),
        (MARKER, "", POST, (HTTP_NOT_FOUND, DEFAULT_404)),
        (NOT_MARKER, "", GET, (HTTP_NOT_FOUND, DEFAULT_404)),
    ):
        if (
            sample(
                host,
                FIXTURE_SOLVER_PATH + suffix,
                tls=False,
                limit=SOLVER_BODY_LIMIT,
                method=method,
            )
            != expected
        ):
            return SOLVER_UNCONFIRMED
    return SOLVER_OBSERVED


def vpn_tls() -> Verdict:
    """Report the public leaf presented for the VPN name, with off-state confirmed.

    The digest is the only thing published: no client profile, application bytes,
    private WebSocket path or credential is ever read or printed.
    """
    if observe() != OFF_OBSERVED:
        return OFF_CONTROL_UNCONFIRMED
    with socket.create_connection((PEER, HTTPS_PORT), timeout=CONNECT_TIMEOUT_SECONDS) as raw:
        ctx = ssl.create_default_context().wrap_socket(raw, server_hostname=VPN_HOST)
        with raw, ctx:
            der = ctx.getpeercert(binary_form=True)
            if not der:
                raise WireRejectedError(NO_PRESENTED_LEAF)
            digest = hashlib.sha256(der).hexdigest()
    if observe() != OFF_OBSERVED:
        return OFF_CONTROL_UNCONFIRMED
    print("vpn-public-leaf-sha256=" + digest)
    return VPN_TLS_OBSERVED


def timed_observe(
    check: Callable[[], Verdict] = observe,
    seconds: int = CONTROL_DEADLINE_SECONDS,
) -> Verdict:
    """Run one check under a hard deadline that a periodic sender cannot reset.

    This standalone POSIX probe runs in its own main thread, so a
    periodic sender cannot reset the deadline, including during TLS
    and header parsing.
    """

    def expired(_signum: int, _frame: FrameType | None) -> None:
        raise TimeoutError(PROBE_DEADLINE)

    handler = signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, seconds)
        return check()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, handler)


def main() -> int:
    """Run the probe for one reviewed argument set and exit on the verdict."""
    checks: dict[tuple[str, ...], Callable[[], Verdict]] = {
        (): observe,
        ("active",): active,
        ("solver",): solver,
        ("vpn-tls",): vpn_tls,
    }
    try:
        result = timed_observe(checks[tuple(sys.argv[1:])])
    except (OSError, ValueError, http.client.HTTPException):
        result = INCOMPLETE
    print(result)
    return int(result not in VERDICTS_OK)


if __name__ == "__main__":
    raise SystemExit(main())
