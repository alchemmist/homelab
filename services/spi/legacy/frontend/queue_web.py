"""Private queue BFF; verified SSO cookie + Traefik-only ingress.

Cookies go only to the fixed TLS auth endpoint, never to the queue backend.
Only two fixed operator routes; no worker token or caller identity is trusted.
"""

import contextlib
import http.client
import http.server
import json
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import override

ORIGIN = "https://rustfs.socrat.alchemmist.xyz"
ASSETS = {
    "/queue/": ("index.html", "text/html; charset=utf-8"),
    "/queue/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/queue/style.css": ("style.css", "text/css; charset=utf-8"),
}
ROUTES = {"/queue/api/list": "/operator/queue/list", "/queue/api/cancel": "/operator/queue/cancel"}
TOKEN = ""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Redirect handler that refuses to follow HTTP redirects."""

    @override
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """Refuse redirects so credentials are never forwarded."""
        return


AUTH = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def expire(sock: socket.socket) -> None:
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


class Handler(http.server.BaseHTTPRequestHandler):
    """HTTP handler serving the SPI queue web UI."""

    @override
    def log_message(self, *_args: object) -> None:
        """Silence default request-line logging."""

    @override
    def handle(self) -> None:
        """Serve one request under a 20-second expiry timer."""
        timer = threading.Timer(20, expire, (self.request,))
        timer.daemon = True
        timer.start()
        try:
            self.request.settimeout(10)
            super().handle()
        finally:
            timer.cancel()

    @override
    def send_error(
        self, _code: int, _message: str | None = None, _explain: str | None = None
    ) -> None:
        """Override error responses with a bare 400 to avoid leaking details."""
        self.send(400, b"", "text/plain")

    def send(
        self,
        status: int,
        body: bytes,
        mime: str = "application/json; charset=utf-8",
        location: str | None = None,
    ) -> None:
        """Write a response from raw bytes with the given status and headers."""
        self.close_connection = True
        self.send_response(status)
        for k, v in {
            "Content-Type": mime,
            "Content-Length": str(len(body)),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Connection": "close",
            "Content-Security-Policy": (
                "default-src 'none'; script-src 'self'; style-src 'self'; "
                "connect-src 'self'; base-uri 'none'; form-action 'none'; "
                "frame-ancestors 'none'; object-src 'none'"
            ),
        }.items():
            self.send_header(k, v)
        if location:
            self.send_header("Location", location)
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(body)

    def valid_host(self) -> bool:
        """Check that the request targets the expected public host."""
        return self.headers.get_all("Host", []) == ["rustfs.socrat.alchemmist.xyz"]

    def authorization(self) -> int:
        # Same trusted auth/nginx endpoint as the private evidence Reader.
        # Never trust caller identity headers or forward cookies to the backend.
        """Validate the session via the trusted auth endpoint and derive roles."""
        cookies = self.headers.get_all("Cookie", [])
        if (
            len(cookies) != 1
            or not cookies[0]
            or len(cookies[0]) > 8192
            or "\r" in cookies[0]
            or "\n" in cookies[0]
        ):
            return 401
        request = urllib.request.Request(
            ORIGIN + "/outpost.goauthentik.io/auth/nginx",
            headers={
                "Cookie": cookies[0],
                "X-Original-URL": ORIGIN + "/queue/",
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "rustfs.socrat.alchemmist.xyz",
                "X-Forwarded-Method": "GET",
            },
        )
        try:
            with AUTH.open(request, timeout=5) as response:
                if response.status not in (200, 204):
                    return 503
                groups = set(response.headers.get("X-authentik-groups", "").split("|"))
                return 200 if groups & {"homelab-owner", "homelab-platform-operator"} else 403
        except (OSError, ValueError, urllib.error.URLError) as error:
            if isinstance(error, urllib.error.HTTPError):
                code = error.code
                error.close()
                return code if code in (401, 403) else 503
            return 503

    def do_GET(self) -> None:
        """Serve the queue view after host and authorization checks."""
        if not self.valid_host():
            self.send(400, b"{}")
            return
        auth = self.authorization()
        if auth != 200:
            if auth == 401:
                self.send(
                    302,
                    b"",
                    location=ORIGIN
                    + "/outpost.goauthentik.io/start?"
                    + urllib.parse.urlencode({"rd": ORIGIN + "/queue/"}),
                )
                return
            self.send(auth, b'{"code":"AUTH_UNAVAILABLE"}')
            return
        if self.path == "/queue":
            self.send(308, b"", location="/queue/")
            return
        asset = ASSETS.get(self.path)
        if not asset:
            self.send(404, b"{}")
            return
        self.send(200, Path(__file__).with_name(asset[0]).read_bytes(), asset[1])

    def _auth_code(self, auth: int) -> str:
        if auth == 401:
            return "AUTH_REQUIRED"
        if auth == 403:
            return "FORBIDDEN"
        return "AUTH_UNAVAILABLE"

    def _body_request_length(self) -> str | None:
        lengths = self.headers.get_all("Content-Length", [])
        if (
            self.headers.get("Transfer-Encoding") is not None
            or len(lengths) != 1
            or len(lengths[0]) > 4
            or not lengths[0].isascii()
            or not lengths[0].isdecimal()
            or not 0 < int(lengths[0]) <= 2048
            or self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json"
        ):
            return None
        return lengths[0]

    def _proxy_queue_request(self, route: str, raw: bytes) -> tuple[int, bytes] | None:
        """Forward a validated request; None means upstream is out of policy."""
        connection = http.client.HTTPConnection(
            "spi-triage.automation.svc.cluster.local", 8080, timeout=8
        )
        try:
            connection.request(
                "POST",
                route,
                body=raw,
                headers={"Content-Type": "application/json", "X-Queue-Token": TOKEN},
            )
            response = connection.getresponse()
            body = response.read(512001)
            if len(body) > 512000 or response.status not in (200, 400, 403, 409):
                return None
            data = json.loads(body)
            if not isinstance(data, dict):
                return None
            return response.status, json.dumps(data).encode()
        finally:
            connection.close()

    def do_POST(self) -> None:
        """Handle an authenticated queue action after host and role checks."""
        if not self.valid_host():
            self.send(400, b"{}")
            return
        auth = self.authorization()
        if auth != 200:
            self.send(auth, json.dumps({"code": self._auth_code(auth)}).encode())
            return
        if (
            self.headers.get_all("Origin", []) != [ORIGIN]
            or self.headers.get("X-SPI-Queue") != "1"
            or self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
        ):
            self.send(403, b'{"code":"CSRF_REJECTED"}')
            return
        route = ROUTES.get(self.path)
        if not route:
            self.send(404, b"{}")
            return
        length = self._body_request_length()
        if length is None:
            self.send(400, b'{"code":"INVALID_REQUEST"}')
            return
        try:
            raw = self.rfile.read(int(length))
            if len(raw) != int(length) or not isinstance(json.loads(raw), dict):
                self.send(400, b'{"code":"INVALID_REQUEST"}')
                return
            result = self._proxy_queue_request(route, raw)
            if result is None:
                self.send(502, b'{"code":"QUEUE_UNAVAILABLE"}')
                return
            self.send(result[0], result[1])
        except (ValueError, OSError, http.client.HTTPException):
            self.send(502, b'{"code":"QUEUE_UNAVAILABLE"}')

    def do_OPTIONS(self) -> None:
        """Reject OPTIONS requests with a 405."""
        self.send(405, b"{}")


class Server(http.server.ThreadingHTTPServer):
    """Threaded HTTP server for the queue web UI."""

    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_class: type[Handler],
        *,
        bind_and_activate: bool = True,
    ) -> None:
        """Initialize the request handler."""
        self.slots = threading.BoundedSemaphore(8)
        super().__init__(server_address, handler_class, bind_and_activate)

    @override
    def process_request(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: tuple[str, int]
    ) -> None:
        """Admit a request only when a concurrency slot is free."""
        if not self.slots.acquire(False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    @override
    def process_request_thread(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: tuple[str, int]
    ) -> None:
        """Process an admitted request and always release its slot."""
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    @override
    def handle_error(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: tuple[str, int]
    ) -> None:
        """Swallow handler errors without echoing untrusted details to the log."""


if __name__ == "__main__":
    TOKEN = Path("/queue-control/token").read_text().strip()
    if len(TOKEN) < 32:
        msg = "QUEUE_ADMIN_TOKEN_REQUIRED"
        raise RuntimeError(msg)
    Server(("0.0.0.0", 8080), Handler).serve_forever()
