"""Native OIDC operator BFF, isolated from worker machine credentials.

Only verified opaque server sessions authorize; caller identity headers are ignored.
The container listens on every interface, but the published name is the only Host
accepted; that pod listener is the reviewed S104 exemption, and the edge admits one
Host name.
Only fixed bounded backend routes; no cookie, OIDC token or worker token forwarding.
Existing open tabs may still use the old /queue/api routes until their next reload,
so those redirects keep answering.
"""

from __future__ import annotations

import contextlib
import http.client
import http.server
import json
import logging
import socket
import sys
import threading
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING, override

if TYPE_CHECKING:
    from _socket import _RetAddress
    from collections.abc import Sequence
    from socketserver import _RequestType

from queue_oidc import OIDC, ORIGIN, STATE_COOKIE, Rejected, Unavailable, cookie

LOGGER = logging.getLogger(__name__)

OIDC_CLIENT: OIDC | None = None
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
ROUTES = {
    "/api/incidents": "/operator/queue/incidents",
    "/api/cancel-batch": "/operator/queue/cancel-batch",
    "/api/list": "/operator/queue/list",
    "/api/cancel": "/operator/queue/cancel",
    "/queue/api/list": "/operator/queue/list",
    "/queue/api/cancel": "/operator/queue/cancel",
}
LEGACY_REDIRECTS = {
    "/queue": "/",
    "/queue/": "/",
    "/queue/app.js": "/app.js",
    "/queue/style.css": "/style.css",
}
TOKEN = ""
BUSY_BODY = b'{"code":"SERVICE_BUSY"}'
BUSY_STATUS_LINE = b"HTTP/1.1 503 Service Unavailable\r\n"
BUSY_HEADERS = (
    b"Content-Type: application/json\r\n"
    b"Cache-Control: no-store\r\n"
    b"Retry-After: 1\r\n"
    b"Connection: close\r\n"
    b"Content-Length: "
)
HOST = "spi.socrat.alchemmist.xyz"
UPSTREAM_HOST = "spi-triage.automation.svc.cluster.local"
UPSTREAM_PORT = 8080
LISTENER_ADDRESS = ("0.0.0.0", 8080)
HTTP_OK = 200
HTTP_BAD_REQUEST = 400
HTTP_UNAUTHORIZED = 401
HTTP_FORBIDDEN = 403
HTTP_NOT_FOUND = 404
HTTP_METHOD_NOT_ALLOWED = 405
HTTP_CONFLICT = 409
HTTP_BAD_GATEWAY = 502
HTTP_UNAVAILABLE = 503
FOUND = 302
SEE_OTHER = 303
PERMANENT_REDIRECT = 308
SINGLE_VALUE = 1
ZERO = 0
CONTENT_SECURITY_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self';"
    " base-uri 'none'; form-action 'none'; frame-ancestors 'none'; object-src 'none'"
)

CSRF_HEADER = "X-SPI-Queue"
CSRF_HEADER_VALUE = "1"
FETCH_SITE_HEADER = "Sec-Fetch-Site"
SAME_ORIGIN = "same-origin"
JSON_MIME = "application/json; charset=utf-8"
HTML_MIME = "text/html; charset=utf-8"
PLAIN_MIME = "text/plain"
JSON_CONTENT_TYPE = "application/json"
REQUEST_TIMEOUT_SECONDS = 10
HANDLER_DEADLINE_SECONDS = 20
ADMISSION_SLOTS = 8
BUSY_SEND_TIMEOUT_SECONDS = 1
TOKEN_MINIMUM_LENGTH = 32
UNKNOWN_REASON = "unknown"
BODY_LIMIT_BYTES = 512000
BULK_BODY_LIMIT_BYTES = 512000
REQUEST_BODY_LIMIT_BYTES = 2048
UPSTREAM_TIMEOUT_SECONDS = 8
UPSTREAM_READ_BYTES = 512001
PUBLIC_PAGES = frozenset(("/signed-out", "/login"))
CONTENT_LENGTH_LIMITS = {"/api/cancel-batch": BULK_BODY_LIMIT_BYTES}
UPSTREAM_ACCEPTED = frozenset((HTTP_OK, HTTP_BAD_REQUEST, HTTP_FORBIDDEN, HTTP_CONFLICT))
SIGNED_OUT = (
    b"<!doctype html><title>SPI signed out</title>"
    b"<p>Signed out of SPI. Your Authentik session is unchanged.</p>"
    b'<a href="/login">Sign in</a>'
)


def busy_response() -> bytes:
    """Render the fixed in-band 503 for a fully admitted server."""
    return BUSY_STATUS_LINE + BUSY_HEADERS + str(len(BUSY_BODY)).encode() + b"\r\n\r\n" + BUSY_BODY


def expire(sock: socket.socket) -> None:
    """Force one stalled handler socket closed when its deadline arrives."""
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


class Handler(http.server.BaseHTTPRequestHandler):
    """Serve the fixed operator UI and its two bounded queue mutations."""

    @override
    def log_message(self, *args: object) -> None:
        """Drop the stdlib access log: it would echo request targets and headers."""

    @override
    def handle(self) -> None:
        """Bound one connection by a hard deadline as well as a socket timeout."""
        timer = threading.Timer(HANDLER_DEADLINE_SECONDS, expire, (self.request,))
        timer.daemon = True
        timer.start()
        try:
            self.request.settimeout(REQUEST_TIMEOUT_SECONDS)
            super().handle()
        finally:
            timer.cancel()

    @override
    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Answer every stdlib error with one opaque 400 and no diagnostic body."""
        self.send(HTTP_BAD_REQUEST, b"", mime=PLAIN_MIME)

    def send(
        self,
        status: int,
        body: bytes,
        mime: str = JSON_MIME,
        location: str | None = None,
        cookies: Sequence[str] = (),
    ) -> None:
        """Write one complete closing response with the fixed security headers."""
        self.close_connection = True
        self.send_response(status)
        for k, v in {
            "Content-Type": mime,
            "Content-Length": str(len(body)),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Connection": "close",
            "Content-Security-Policy": CONTENT_SECURITY_POLICY,
        }.items():
            self.send_header(k, v)
        if location:
            self.send_header("Location", location)
        for value in cookies:
            self.send_header("Set-Cookie", value)
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body)

    def valid_host(self) -> bool:
        """Accept exactly the one published origin, never a caller-chosen Host."""
        return self.headers.get_all("Host", []) == [HOST]

    def authorization(self) -> int:
        """Return the status one request earns from its verified server session."""
        if OIDC_CLIENT is None:
            return HTTP_UNAVAILABLE
        return HTTP_OK if OIDC_CLIENT.authorized(self.headers) else HTTP_UNAUTHORIZED

    def callback(self, query: str) -> None:
        """Exchange one verified OIDC callback for the operator session."""
        if OIDC_CLIENT is None:
            self.send(HTTP_UNAVAILABLE, b'{"code":"AUTH_UNAVAILABLE"}')
            return
        try:
            session = OIDC_CLIENT.finish(query, self.headers)
            self.send(
                SEE_OTHER,
                b"",
                location="/",
                cookies=(session, cookie(STATE_COOKIE)),
            )
        except Rejected:
            self.send(
                HTTP_UNAUTHORIZED,
                b'{"code":"OIDC_REJECTED"}',
                cookies=(cookie(STATE_COOKIE),),
            )
        except Unavailable:
            self.send(
                HTTP_UNAVAILABLE,
                b'{"code":"AUTH_UNAVAILABLE"}',
                cookies=(cookie(STATE_COOKIE),),
            )

    def login(self) -> None:
        """Start one PKCE flow, or say so without ever storing browser state."""
        if OIDC_CLIENT is None:
            self.send(HTTP_UNAVAILABLE, b'{"code":"AUTH_UNAVAILABLE"}')
            return
        try:
            location, state = OIDC_CLIENT.begin()
            self.send(FOUND, b"", location=location, cookies=(state,))
        except (Rejected, Unavailable):
            self.send(HTTP_UNAVAILABLE, b'{"code":"AUTH_UNAVAILABLE"}')

    def do_GET(self) -> None:
        """Serve the fixed assets, the OIDC round trip and the legacy redirects."""
        if not self.valid_host():
            return self.send(HTTP_BAD_REQUEST, b"{}")
        path = urllib.parse.urlsplit(self.path)
        if path.path == "/oauth/callback":
            return self.callback(path.query)
        if self.path in PUBLIC_PAGES:
            return self.public_page(self.path)
        return self.authorized_get()

    def public_page(self, path: str) -> None:
        """Answer the two pages reachable without a session."""
        if path == "/signed-out":
            return self.send(HTTP_OK, SIGNED_OUT, HTML_MIME)
        return self.login()

    def authorized_get(self) -> None:
        """Serve one authenticated asset, redirect or report one missing path."""
        auth = self.authorization()
        if auth != HTTP_OK:
            return self.unauthorized_get(auth)
        if self.path in LEGACY_REDIRECTS:
            return self.send(PERMANENT_REDIRECT, b"", location=LEGACY_REDIRECTS[self.path])
        asset = ASSETS.get(self.path)
        if not asset:
            return self.send(HTTP_NOT_FOUND, b"{}")
        return self.send(HTTP_OK, Path(__file__).with_name(asset[0]).read_bytes(), asset[1])

    def unauthorized_get(self, auth: int) -> None:
        """Send one signed-in page to login or report one auth-backend failure."""
        if auth == HTTP_UNAUTHORIZED:
            return self.send(FOUND, b"", location="/login")
        return self.send(auth, b'{"code":"AUTH_UNAVAILABLE"}')

    def challenge(self, auth: int) -> None:
        """Answer one unauthorized mutation without contacting the worker."""
        code = "AUTH_REQUIRED" if auth == HTTP_UNAUTHORIZED else "AUTH_UNAVAILABLE"
        if auth == HTTP_FORBIDDEN:
            code = "FORBIDDEN"
        self.send(auth, json.dumps({"code": code}).encode())

    def upstream_failure(self, reason: str) -> None:
        """Report one unavailable worker with one opaque 502.

        URLs, cookies, request/response bodies and exception text are
        never logged.
        """
        LOGGER.warning("queue_upstream_unavailable reason=%s", reason)
        self.send(HTTP_BAD_GATEWAY, b'{"code":"QUEUE_UNAVAILABLE"}')

    def request_length(self, limit: int) -> int | None:
        """Return one exact decimal body length inside the route bound, else None."""
        lengths = self.headers.get_all("Content-Length", [])
        if (
            self.headers.get("Transfer-Encoding") is not None
            or len(lengths) != SINGLE_VALUE
            or len(lengths[0]) > len(str(limit))
            or not lengths[0].isascii()
            or not lengths[0].isdecimal()
            or not ZERO < int(lengths[0]) <= limit
            or self.headers.get("Content-Type", "").split(";")[0].strip() != JSON_CONTENT_TYPE
        ):
            return None
        return int(lengths[0])

    def relay(self, route: str, length: int) -> None:
        """Forward one bounded JSON mutation to the fixed worker route."""
        connection: http.client.HTTPConnection | None = None
        try:
            raw = self.rfile.read(length)
            if len(raw) != length or not isinstance(json.loads(raw), dict):
                return self.send(HTTP_BAD_REQUEST, b'{"code":"INVALID_REQUEST"}')
            connection = http.client.HTTPConnection(
                UPSTREAM_HOST, UPSTREAM_PORT, timeout=UPSTREAM_TIMEOUT_SECONDS
            )
            connection.request(
                "POST",
                route,
                body=raw,
                headers={"Content-Type": "application/json", "X-Queue-Token": TOKEN},
            )
            return self.upstream_answer(connection.getresponse())
        except (TypeError, ValueError, OSError, http.client.HTTPException) as error:
            return self.upstream_failure(type(error).__name__)
        finally:
            if connection:
                connection.close()

    def upstream_answer(self, response: http.client.HTTPResponse) -> None:
        """Forward one accepted worker answer, else report one opaque 502."""
        body = response.read(UPSTREAM_READ_BYTES)
        if len(body) > BODY_LIMIT_BYTES or response.status not in UPSTREAM_ACCEPTED:
            return self.send(HTTP_BAD_GATEWAY, b'{"code":"QUEUE_UNAVAILABLE"}')
        data = json.loads(body)
        if not isinstance(data, dict):
            msg = "worker returned a non-object response"
            raise ValueError(msg)
        return self.send(response.status, json.dumps(data).encode())

    def do_POST(self) -> None:
        """Authorize, CSRF-check and relay one bounded queue mutation."""
        if not self.valid_host():
            return self.send(HTTP_BAD_REQUEST, b"{}")
        auth = self.authorization()
        if auth != HTTP_OK:
            return self.challenge(auth)
        if not self.same_site():
            return self.send(HTTP_FORBIDDEN, b'{"code":"CSRF_REJECTED"}')
        if self.path == "/logout":
            return self.logout()
        return self.mutate()

    def same_site(self) -> bool:
        """Require the one published origin plus the unreadable CSRF header."""
        return (
            self.headers.get_all("Origin", []) == [ORIGIN]
            and self.headers.get(CSRF_HEADER) == CSRF_HEADER_VALUE
            and self.headers.get(FETCH_SITE_HEADER, SAME_ORIGIN) == SAME_ORIGIN
        )

    def logout(self) -> None:
        """Expire one verified server session without touching the worker."""
        if OIDC_CLIENT is None:
            return self.send(HTTP_UNAVAILABLE, b'{"code":"AUTH_UNAVAILABLE"}')
        return self.send(HTTP_OK, b"{}", cookies=(OIDC_CLIENT.logout(self.headers),))

    def mutate(self) -> None:
        """Relay one allow-listed mutation with one accepted body length."""
        route = ROUTES.get(self.path)
        if not route:
            return self.send(HTTP_NOT_FOUND, b"{}")
        limit = CONTENT_LENGTH_LIMITS.get(self.path, REQUEST_BODY_LIMIT_BYTES)
        length = self.request_length(limit)
        if length is None:
            return self.send(HTTP_BAD_REQUEST, b'{"code":"INVALID_REQUEST"}')
        return self.relay(route, length)

    def do_OPTIONS(self) -> None:
        """Reject every preflight: this BFF is same-site and never CORS-enabled."""
        self.send(HTTP_METHOD_NOT_ALLOWED, b"{}")


class Server(http.server.ThreadingHTTPServer):
    """Admit a fixed number of concurrent handler threads for the operator UI."""

    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str | bytes | bytearray, int],
        RequestHandlerClass: type[http.server.BaseHTTPRequestHandler],
        bind_and_activate: bool = True,
    ) -> None:
        """Bind the admission semaphore before the first listener thread starts."""
        self.slots = threading.BoundedSemaphore(ADMISSION_SLOTS)
        super().__init__(server_address, RequestHandlerClass, bind_and_activate)

    @override
    def process_request(self, request: _RequestType, client_address: _RetAddress) -> None:
        """Admit the connection, or answer 503 in-band before dropping the socket.

        Closing without an HTTP response would become a misleading
        proxy 502, so the busy answer is sent before the drop.
        """
        if not self.slots.acquire(blocking=False):
            response = busy_response()
            LOGGER.warning("queue_frontend_busy")
            try:
                if isinstance(request, socket.socket):
                    request.settimeout(BUSY_SEND_TIMEOUT_SECONDS)
                    request.sendall(response)
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    @override
    def process_request_thread(self, request: _RequestType, client_address: _RetAddress) -> None:
        """Run one request, then hand its admission slot back."""
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    @override
    def handle_error(self, request: _RequestType, client_address: _RetAddress) -> None:
        """Log only the exception class: no peer, target, header or body detail."""
        kind = sys.exc_info()[0]
        name = kind.__name__ if kind is not None else UNKNOWN_REASON
        LOGGER.warning("queue_request_failed reason=%s", name)


def bootstrap() -> tuple[OIDC, str]:
    """Load the fixed OIDC credential and the queue-admin secret, or refuse."""
    oidc = OIDC.from_file()
    token = Path("/queue-control/token").read_text().strip()
    if len(token) < TOKEN_MINIMUM_LENGTH:
        msg = "QUEUE_ADMIN_TOKEN_REQUIRED"
        raise RuntimeError(msg)
    return oidc, token


def main() -> None:
    """Publish the two verified credentials as module state, then serve."""
    global OIDC_CLIENT, TOKEN
    OIDC_CLIENT, TOKEN = bootstrap()
    Server(LISTENER_ADDRESS, Handler).serve_forever()


if __name__ == "__main__":
    main()
