"""SSO-protected, bounded, integrity-checked artifact reader; private read-only S3 upstream.

No cookies, caller identity headers, request paths or bodies are logged.
Module-level constants are owned here: HEADER_SECONDS / REQUEST_SECONDS /
UPSTREAM_SECONDS are absolute elapsed budgets, held in addition to
individual socket inactivity limits; PREVIEW_TYPES lists explicit types only
because arbitrary S3 metadata must not be able to turn a download into active
HTML; and the ServerRequest / ClientAddress / BindHost / BindAddress aliases
spell the ThreadingMixIn hook shapes for both stream and datagram servers.
"""

import contextlib
import datetime
import hashlib
import hmac
import http.client
import http.server
import json
import os
import re
import socket
import socketserver
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import IO, Never, cast, override

HOST = "rustfs.socrat.alchemmist.xyz"
ORIGIN = "https://" + HOST
LEGACY_HOST = "spi-evidence.socrat.alchemmist.xyz"
AUTH_PATH = "/outpost.goauthentik.io/auth/nginx"
S3_HOST = "rustfs.rustfs.svc.cluster.local"
S3_PORT = 9000
S3_ENDPOINT = "http://" + S3_HOST + ":" + str(S3_PORT)
KEY = re.compile(
    r"/spi/v1/[0-9a-f]{64}/[0-9a-f]{64}/(?:manifest\.json|E[0-9]{3}-[A-Za-z0-9._-]{1,100})\Z"
)
MAX_BYTES = 2 * 1024 * 1024
MAX_COOKIE_LENGTH = 8192
MAX_ARTIFACT_ROWS = 1000
OK_STATUS = 200
NO_CONTENT_STATUS = 204
FOUND_REDIRECT_STATUS = 302
PERMANENT_REDIRECT_STATUS = 308
UNAUTHORIZED_STATUS = 401
FORBIDDEN_STATUS = 403
NOT_FOUND_STATUS = 404
METHOD_NOT_ALLOWED_STATUS = 405
MISDIRECTED_STATUS = 421
UNSATISFIABLE_RANGE_STATUS = 416
PARTIAL_CONTENT_STATUS = 206
BAD_REQUEST_STATUS = 400
BAD_GATEWAY_STATUS = 502
SERVICE_UNAVAILABLE_STATUS = 503
ADMITTED_AUTH_STATUSES = (OK_STATUS, NO_CONTENT_STATUS)
ELIGIBLE_GROUPS = frozenset({"homelab-owner", "homelab-platform-operator"})


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Redirect handler that refuses to follow HTTP redirects."""

    @override
    def redirect_request(
        self,
        _request: urllib.request.Request | None,
        response: IO[bytes] | None,
        _code: int,
        _message: str,
        _headers: http.client.HTTPMessage,
        _newurl: str,
    ) -> Never:
        """Close the response and refuse redirects instead of following them."""
        if response is not None:
            response.close()
        msg = "redirect denied"
        raise ValueError(msg)


HEADER_SECONDS = 15
REQUEST_SECONDS = 45
UPSTREAM_SECONDS = 10
MAX_CONNECTIONS = 8


def _kill_deadline(sock: socket.socket | None) -> Never:
    """Close a socket that missed the upstream deadline and fail the call."""
    if sock is not None:
        expire(sock)
    msg = "upstream deadline"
    raise TimeoutError(msg)


def expire(sock: socket.socket) -> None:
    """Close one socket without surfacing peer resets."""
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


def watchdog(sock: socket.socket, seconds: float) -> threading.Timer:
    """Arm a timer that expires the socket after the given seconds."""
    timer = threading.Timer(seconds, expire, (sock,))
    timer.daemon = True
    timer.start()
    return timer


class DeadlineResponse(http.client.HTTPResponse):
    """Response that counts reads against the artifact deadline."""

    deadline_timer: threading.Timer

    @override
    def close(self) -> None:
        """Close the underlying response, clearing the transfer flag."""
        try:
            super().close()
        finally:
            timer = getattr(self, "deadline_timer", None)
            if timer is not None:
                timer.cancel()


class DeadlineConnection:
    """Connection base wiring the deadline-aware response class."""

    response_class: type[http.client.HTTPResponse] = DeadlineResponse
    sock: socket.socket | None
    deadline_timer: threading.Timer

    def connect(self) -> None:
        """Connect under an absolute deadline watched by a timer."""
        start = time.monotonic()
        self.deadline_expired = False
        self.response_owns_deadline = False
        connected_socket: list[socket.socket | None] = []

        def abort() -> None:
            self.deadline_expired = True
            sock = (
                self.sock
                if self.sock is not None
                else (connected_socket[0] if connected_socket else None)
            )
            if sock is not None:
                expire(sock)

        self.deadline_timer = threading.Timer(UPSTREAM_SECONDS, abort)
        self.deadline_timer.daemon = True
        self.deadline_timer.start()
        try:
            cast("http.client.HTTPConnection", super()).connect()
            sock = self.sock
            connected_socket.append(sock)
            if self.deadline_expired or time.monotonic() - start >= UPSTREAM_SECONDS:
                _kill_deadline(sock)
        except BaseException:
            self.close()
            raise

    def getresponse(self) -> DeadlineResponse:
        """Read the response while keeping the deadline watchdog alive.

        HTTPConnection closes/detaches its socket before returning a response
        with Connection: close. The response's file still owns the descriptor,
        so its watchdog is kept alive until that response is explicitly closed.
        """
        self.transferring_response = True
        try:
            response = cast(
                "DeadlineResponse",
                cast("http.client.HTTPConnection", super()).getresponse(),
            )
            response.deadline_timer = self.deadline_timer
            self.response_owns_deadline = True
        except BaseException:
            self.deadline_timer.cancel()
            raise
        else:
            return response
        finally:
            self.transferring_response = False

    def close(self) -> None:
        """Cancel the deadline timer unless the transfer owns the deadline."""
        timer = getattr(self, "deadline_timer", None)
        if timer and not (
            getattr(self, "transferring_response", False)
            or getattr(self, "response_owns_deadline", False)
        ):
            timer.cancel()
        cast("http.client.HTTPConnection", super()).close()


class HTTPConnection(DeadlineConnection, http.client.HTTPConnection):
    """Plain HTTP connection with deadline-bounded responses."""


class HTTPSConnection(DeadlineConnection, http.client.HTTPSConnection):
    """TLS HTTP connection with deadline-bounded responses."""


class HTTPHandler(urllib.request.HTTPHandler):
    """URL handler returning deadline-bounded HTTP connections."""

    @override
    def http_open(self, request: urllib.request.Request) -> http.client.HTTPResponse:
        """Open HTTP connections through the deadline-aware handler."""
        return self.do_open(HTTPConnection, request)


class HTTPSHandler(urllib.request.HTTPSHandler):
    """URL handler returning deadline-bounded HTTPS connections."""

    _context: ssl.SSLContext

    @override
    def https_open(self, request: urllib.request.Request) -> http.client.HTTPResponse:
        """Open HTTPS connections through the deadline-aware handler."""
        return self.do_open(HTTPSConnection, request, context=self._context)


def opener() -> urllib.request.OpenerDirector:
    """Build the proxy-refusing opener used by tests and the deadline harness.

    Environment proxy settings must not redirect private S3/auth traffic.
    """
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), NoRedirect(), HTTPHandler(), HTTPSHandler()
    )


def valid_key(path: str) -> str:
    """Accept only the reviewed immutable evidence key form."""
    if not KEY.fullmatch(path) or ".." in path:
        msg = "invalid key"
        raise ValueError(msg)
    return path[1:]


def sign(
    method: str,
    url: str,
    access: str,
    secret: str,
    now: datetime.datetime | None = None,
) -> dict[str, str]:
    """AWS SigV4 GET signature; canonical URI encoded exactly once."""
    u = urllib.parse.urlsplit(url)
    if u.query or u.fragment or u.username or u.password:
        msg = "invalid upstream"
        raise ValueError(msg)
    moment = now or datetime.datetime.now(datetime.UTC)
    stamp = moment.strftime("%Y%m%dT%H%M%SZ")
    day = stamp[:8]
    digest = hashlib.sha256(b"").hexdigest()
    headers = {"host": u.netloc, "x-amz-content-sha256": digest, "x-amz-date": stamp}
    names = ";".join(sorted(headers))
    canonical = "\n".join(
        [
            method,
            urllib.parse.quote(u.path, safe="/~"),
            "",
            "".join(k + ":" + headers[k] + "\n" for k in sorted(headers)),
            names,
            digest,
        ]
    )
    region = "us-east-1"
    scope = day + "/" + region + "/s3/aws4_request"
    message = (
        "AWS4-HMAC-SHA256\n"
        + stamp
        + "\n"
        + scope
        + "\n"
        + hashlib.sha256(canonical.encode()).hexdigest()
    )
    key = ("AWS4" + secret).encode()
    for part in (day, region, "s3", "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    signature = hmac.new(key, message.encode(), hashlib.sha256).hexdigest()
    headers["Authorization"] = (
        "AWS4-HMAC-SHA256 Credential="
        + access
        + "/"
        + scope
        + ", SignedHeaders="
        + names
        + ", Signature="
        + signature
    )
    return headers


def bounded(response: http.client.HTTPResponse) -> bytes:
    """Read one bounded uncompressed response body."""
    if (
        response.status != OK_STATUS
        or response.headers.get("Content-Encoding", "identity") != "identity"
    ):
        msg = "invalid response"
        raise ValueError(msg)
    length = response.headers.get("Content-Length", "")
    if not length.isascii() or not length.isdigit() or int(length) > MAX_BYTES:
        msg = "invalid length"
        raise ValueError(msg)
    body = response.read(int(length) + 1)
    if len(body) != int(length):
        msg = "length mismatch"
        raise ValueError(msg)
    return body


class Reader:
    """Artifact reader backed by the gateway opener."""

    def __init__(self) -> None:
        """Bind the fixed auth and S3 endpoints the reader depends on."""
        self.auth = os.environ["AUTH_URL"]
        if self.auth != ORIGIN + AUTH_PATH:
            msg = "fixed auth origin required"
            raise ValueError(msg)
        self.s3 = os.environ.get("S3_ENDPOINT", S3_ENDPOINT)
        if self.s3 != S3_ENDPOINT:
            msg = "fixed S3 service required"
            raise ValueError(msg)
        self.access = os.environ["S3_ACCESS_KEY"]
        self.secret = os.environ["S3_SECRET_KEY"]

    def authorized(self, cookie: str | None) -> bool:
        """Check the session cookie against the authorization endpoint."""
        return self.authorization(cookie) == OK_STATUS

    def authorization(self, cookie: str | None) -> int:
        """Validate the cookie with the auth proxy and return its status code."""
        if not cookie or len(cookie) > MAX_COOKIE_LENGTH or "\r" in cookie or "\n" in cookie:
            return UNAUTHORIZED_STATUS
        try:
            connection = HTTPSConnection(HOST, timeout=5)
            try:
                connection.request(
                    "GET",
                    AUTH_PATH,
                    headers={
                        "Cookie": cookie,
                        "X-Original-URL": ORIGIN + "/spi/v1/",
                        "X-Forwarded-Proto": "https",
                        "X-Forwarded-Host": HOST,
                        "X-Forwarded-Method": "GET",
                    },
                )
                response = connection.getresponse()
                groups = set(response.headers.get("X-authentik-groups", "").split("|"))
                if response.status not in ADMITTED_AUTH_STATUSES:
                    if response.status in (UNAUTHORIZED_STATUS, FORBIDDEN_STATUS):
                        return response.status
                    return SERVICE_UNAVAILABLE_STATUS
                return OK_STATUS if groups & ELIGIBLE_GROUPS else FORBIDDEN_STATUS
            finally:
                connection.close()
        except (OSError, ValueError, http.client.HTTPException):
            return SERVICE_UNAVAILABLE_STATUS

    def object(self, key: str) -> bytes:
        """Fetch one signed object body from the evidence bucket."""
        url = self.s3 + "/spi-evidence/" + key
        connection = HTTPConnection(S3_HOST, S3_PORT, timeout=10)
        try:
            connection.request(
                "GET", "/spi-evidence/" + key, headers=sign("GET", url, self.access, self.secret)
            )
            return bounded(connection.getresponse())
        finally:
            connection.close()

    def read(self, key: str) -> bytes:
        """Validate the key and return the object body and its manifest."""
        valid_key("/" + key)
        prefix, filename = key.rsplit("/", 1)
        event, manifest_hash = prefix.split("/")[-2:]
        manifest = self.object(prefix + "/manifest.json")
        if hashlib.sha256(manifest).hexdigest() != manifest_hash:
            msg = "manifest hash mismatch"
            raise ValueError(msg)
        document = json.loads(manifest.decode("ascii"))
        if (
            not isinstance(document, dict)
            or document.get("event_key") != event
            or document.get("format") not in ("socrat-evidence-v2", "socrat-evidence-v3")
        ):
            msg = "manifest identity mismatch"
            raise ValueError(msg)
        if filename == "manifest.json":
            return manifest
        rows = document.get("artifacts")
        if not isinstance(rows, list) or len(rows) > MAX_ARTIFACT_ROWS:
            msg = "invalid manifest"
            raise ValueError(msg)
        matches = [
            r
            for r in rows
            if isinstance(r, dict)
            and isinstance(r.get("id"), str)
            and isinstance(r.get("name"), str)
            and r["id"] + "-" + r["name"] == filename
        ]
        if len(matches) != 1:
            msg = "unlisted file"
            raise ValueError(msg)
        row = matches[0]
        binary = document["format"] == "socrat-evidence-v3"
        size = row.get("stored_bytes" if binary else "stored_chars")
        if type(size) is not int or not 0 <= size <= (MAX_BYTES if binary else 90000):
            msg = "invalid artifact length"
            raise ValueError(msg)
        body = self.object(key)
        if len(body) != size or hashlib.sha256(body).hexdigest() != row.get("sha256"):
            msg = "artifact hash mismatch"
            raise ValueError(msg)
        if not binary:
            body.decode("ascii")
        return body


PREVIEW_TYPES = {
    "json": "application/json; charset=utf-8",
    "txt": "text/plain; charset=utf-8",
    "log": "text/plain; charset=utf-8",
    "csv": "text/plain; charset=utf-8",
    "yaml": "text/plain; charset=utf-8",
    "yml": "text/plain; charset=utf-8",
    "pdf": "application/pdf",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "avif": "image/avif",
    "mp4": "video/mp4",
    "webm": "video/webm",
    "ogv": "video/ogg",
    "mp3": "audio/mpeg",
    "ogg": "audio/ogg",
    "wav": "audio/wav",
}


def presentation(filename: str | None) -> tuple[str, bool]:
    """Pick the preview MIME type for a reviewed artifact extension."""
    suffix = (filename or "").rsplit(".", 1)[-1].lower()
    mime = PREVIEW_TYPES.get(suffix)
    return (mime, True) if mime else ("application/octet-stream", False)


def byte_range(value: str, size: int) -> tuple[int, int]:
    """Parse one byte-range header against the artifact size."""
    match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", value)
    if not match or not size or not any(match.groups()):
        msg = "invalid range"
        raise ValueError(msg)
    first, last = match.groups()
    if not first:
        count = int(last)
        if count == 0:
            msg = "empty suffix"
            raise ValueError(msg)
        return max(0, size - count), size - 1
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    if start >= size or start > end:
        msg = "unsatisfiable range"
        raise ValueError(msg)
    return start, end


class Handler(http.server.BaseHTTPRequestHandler):
    """HTTP handler serving rustfs artifacts to callers."""

    server_version = "ArtifactReader"
    sys_version = ""
    raw_requestline: bytes

    @override
    def setup(self) -> None:
        """Arm header and request watchdogs around each request."""
        self.request.settimeout(HEADER_SECONDS)
        self.header_timer = watchdog(self.request, HEADER_SECONDS)
        self.request_timer = watchdog(self.request, REQUEST_SECONDS)
        super().setup()

    @override
    def finish(self) -> None:
        """Finish the request and cancel both watchdog timers."""
        try:
            super().finish()
        finally:
            self.header_timer.cancel()
            self.request_timer.cancel()

    @override
    def log_message(self, *args: object) -> None:
        """Suppress default request-line logging."""

    def do_GET(self) -> None:
        """Dispatch GET through the common answer path."""
        self.answer()

    def do_HEAD(self) -> None:
        """Dispatch HEAD through the common answer path."""
        self.answer()

    def do_POST(self) -> None:
        """Dispatch POST through the common answer path."""
        self.answer()

    def do_PUT(self) -> None:
        """Dispatch PUT through the common answer path."""
        self.do_POST()

    def do_DELETE(self) -> None:
        """Dispatch DELETE through the common answer path."""
        self.do_POST()

    def do_OPTIONS(self) -> None:
        """Dispatch OPTIONS through the common answer path."""
        self.do_POST()

    def do_PATCH(self) -> None:
        """Dispatch PATCH through the common answer path."""
        self.do_POST()

    def raw_target(self) -> str:
        """Return the exact unnormalized request target."""
        target = self.raw_requestline.split()[1].decode("ascii")
        if target != self.path:
            msg = "normalized target denied"
            raise ValueError(msg)
        return target

    def legacy_redirect(self) -> None:
        """Answer the fixed legacy authority with an exact permanent redirect.

        Only a fixed legacy authority may redirect, with an exact validated raw
        immutable key. Queries, forwarded headers, and caller hosts are never
        reflected.
        """
        if self.command not in ("GET", "HEAD"):
            self.respond(METHOD_NOT_ALLOWED_STATUS)
            return
        try:
            target = self.raw_target()
            valid_key(target)
        except (ValueError, IndexError):
            self.respond(NOT_FOUND_STATUS)
            return
        self.respond(PERMANENT_REDIRECT_STATUS, location=ORIGIN + target)

    def authenticate(self) -> bool:
        """Authenticate via the reader, answering unauthorized callers here."""
        cookies = self.headers.get_all("Cookie", [])
        auth_status = UNAUTHORIZED_STATUS
        if len(cookies) == 1:
            reader = cast("Server", self.server).reader
            auth_status = reader.authorization(cookies[0])
        if auth_status == OK_STATUS:
            return True
        self.offer_sso(auth_status)
        return False

    def offer_sso(self, auth_status: int) -> None:
        """Answer unauthorized callers, sending browsers through SSO.

        Browser clicks must enter SSO and return to the exact file, not stop at
        an empty 401. The origin is never derived from caller headers and
        object existence is never inspected before authentication.
        """
        if auth_status != UNAUTHORIZED_STATUS:
            self.respond(auth_status)
            return
        location = None
        if self.command == "GET" and "text/html" in self.headers.get("Accept", "").lower():
            try:
                target = self.raw_target()
                valid_key(target)
                location = (
                    ORIGIN
                    + "/outpost.goauthentik.io/start?"
                    + urllib.parse.urlencode({"rd": ORIGIN + target})
                )
            except (ValueError, IndexError):
                pass
        self.respond(FOUND_REDIRECT_STATUS if location else UNAUTHORIZED_STATUS, location=location)

    def serve_artifact(self) -> None:
        """Serve the requested artifact or the reader landing page."""
        try:
            target = self.raw_target()
            if target == "/":
                self.respond(
                    OK_STATUS,
                    body=b"Socrat evidence reader. Open an artifact link from an incident issue.\n",
                )
                return
            key = valid_key(target)
        except (ValueError, IndexError):
            self.respond(NOT_FOUND_STATUS)
            return
        try:
            body = cast("Server", self.server).reader.read(key)
        except (OSError, ValueError, urllib.error.URLError, http.client.HTTPException) as error:
            if isinstance(error, urllib.error.HTTPError):
                error.close()
            self.respond(BAD_GATEWAY_STATUS)
            return
        filename = key.rsplit("/", 1)[1]
        ranges = self.headers.get_all("Range", []) if self.command == "GET" else []
        self.serve_body(body, filename, ranges)

    def serve_body(self, body: bytes, filename: str, ranges: "list[str]") -> None:
        """Answer with the full artifact or exactly one requested range."""
        if not ranges:
            self.respond(OK_STATUS, body=body, filename=filename)
            return
        if len(ranges) != 1:
            self.respond(UNSATISFIABLE_RANGE_STATUS, content_range=f"bytes */{len(body)}")
            return
        try:
            start, end = byte_range(ranges[0], len(body))
        except ValueError:
            self.respond(UNSATISFIABLE_RANGE_STATUS, content_range=f"bytes */{len(body)}")
            return
        self.respond(
            PARTIAL_CONTENT_STATUS,
            body=body[start : end + 1],
            filename=filename,
            content_range=f"bytes {start}-{end}/{len(body)}",
        )

    def answer(self) -> None:
        """Route one request through the reviewed policy steps.

        Authentication precedes canonical validation and error responses, and
        X-auth headers are never trusted.
        """
        self.close_connection = True
        self.header_timer.cancel()
        hosts = self.headers.get_all("Host", [])
        if hosts == [LEGACY_HOST]:
            self.legacy_redirect()
            return
        if hosts != [HOST]:
            self.respond(MISDIRECTED_STATUS)
            return
        if not self.authenticate():
            return
        if self.command not in ("GET", "HEAD"):
            self.respond(METHOD_NOT_ALLOWED_STATUS)
            return
        self.serve_artifact()

    @override
    def send_error(
        self, _code: int, _message: str | None = None, _explain: str | None = None
    ) -> None:
        """Answer every parser error with an opaque 400.

        Parser/unsupported-method errors must not echo raw request lines or
        distinguish paths to unauthenticated callers.
        """
        self.close_connection = True
        self.respond(BAD_REQUEST_STATUS)

    def respond(
        self,
        status: int,
        *,
        body: bytes = b"",
        filename: str | None = None,
        content_range: str | None = None,
        location: str | None = None,
    ) -> None:
        """Write the response with fixed security headers and body framing."""
        mime, inline = presentation(filename) if filename else ("text/plain; charset=utf-8", True)
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "private, no-store" if filename else "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; "
            "img-src 'self' data:; "
            "media-src 'self'; "
            "object-src 'self'; "
            "style-src 'unsafe-inline'; "
            "base-uri 'none'; "
            "form-action 'none'; "
            "frame-ancestors 'none'",
        )
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(body)))
        if location:
            self.send_header("Location", location)
        if status == METHOD_NOT_ALLOWED_STATUS:
            self.send_header("Allow", "GET, HEAD")
        if status == UNAUTHORIZED_STATUS:
            self.send_header(
                "Link",
                "<"
                + ORIGIN
                + "/outpost.goauthentik.io/start?"
                + urllib.parse.urlencode({"rd": ORIGIN + "/spi/v1/"})
                + '>; rel="authenticate"',
            )
        if filename:
            self.send_header("Accept-Ranges", "bytes")
            self.send_header(
                "Content-Disposition",
                ("inline" if inline else "attachment") + '; filename="' + filename + '"',
            )
        if content_range:
            self.send_header("Content-Range", content_range)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)


type ServerRequest = socket.socket | tuple[bytes, socket.socket]
type ClientAddress = tuple[str, int] | tuple[str, int, int, int]
type BindHost = str | bytes | bytearray
type BindAddress = tuple[BindHost, int] | tuple[BindHost, int, int, int]


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """Threaded HTTP server for the artifact reader.

    Admission is bounded by the slots semaphore; excess connections are closed
    without spawning workers. The production entry point binds the empty
    address on purpose: the chart's Service reaches the pod through the
    container network.
    """

    daemon_threads = True
    reader: "Reader"
    slots: threading.BoundedSemaphore

    def __init__(
        self,
        server_address: BindAddress,
        RequestHandlerClass: type[socketserver.BaseRequestHandler],
        bind_and_activate: bool = True,
    ) -> None:
        """Bind the connection semaphore before the first listener thread starts."""
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(server_address, RequestHandlerClass, bind_and_activate)

    @override
    def process_request(self, request: ServerRequest, client_address: ClientAddress) -> None:
        """Admit a request only when a connection slot is free."""
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    @override
    def process_request_thread(self, request: ServerRequest, client_address: ClientAddress) -> None:
        """Process an admitted request and always release its slot."""
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    @override
    def handle_error(self, request: ServerRequest, client_address: ClientAddress) -> None:
        """Swallow handler errors without echoing request or upstream context.

        Network resets/timeouts must not emit request context or upstream errors.
        """


if __name__ == "__main__":
    server = Server(("", 8080), Handler)
    server.reader = Reader()
    server.serve_forever()
