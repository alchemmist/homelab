"""SSO-protected, bounded, integrity-checked artifact reader; private read-only S3 upstream.

No cookies, caller identity headers, request paths or bodies are logged.
The header and request budgets are absolute elapsed budgets, in addition to
the individual socket inactivity limits.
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
KEY = re.compile(
    r"/spi/v1/[0-9a-f]{64}/[0-9a-f]{64}/(?:manifest\.json|E[0-9]{3}-[A-Za-z0-9._-]{1,100})\Z"
)
MAX_BYTES = 2 * 1024 * 1024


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


def expire(sock: socket.socket) -> None:
    """Shut the socket down, ignoring a peer that already disconnected."""
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


def watchdog(sock: socket.socket, seconds: float) -> threading.Timer:
    """Arm a daemon timer that expires the socket after the given budget."""
    timer = threading.Timer(seconds, expire, (sock,))
    timer.daemon = True
    timer.start()
    return timer


class DeadlineResponse(http.client.HTTPResponse):
    """Response that counts reads against the artifact deadline."""

    deadline_timer: threading.Timer

    @override
    def close(self) -> None:
        """Close the underlying response and cancel its watchdog timer."""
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
                if sock is not None:
                    expire(sock)
                msg = "upstream deadline"
                raise TimeoutError(msg)
        except BaseException:
            self.close()
            raise

    def getresponse(self) -> DeadlineResponse:
        """Read the response while keeping the deadline watchdog alive.

        HTTPConnection closes/detaches its socket before returning a response
        with Connection: close. The response's file still owns the descriptor,
        so its watchdog stays armed until that response is explicitly closed.
        """
        self.transferring_response = True
        try:
            response = cast(
                "DeadlineResponse",
                cast("http.client.HTTPConnection", super()).getresponse(),
            )
            response.deadline_timer = self.deadline_timer
            self.response_owns_deadline = True
            return response
        except BaseException:
            self.deadline_timer.cancel()
            raise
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
    """Build an opener that skips proxies and refuses redirects.

    Environment proxy settings must not redirect private S3/auth traffic.
    """
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), NoRedirect(), HTTPHandler(), HTTPSHandler()
    )


def valid_key(path: str) -> str:
    """Validate an immutable evidence key and strip its leading slash."""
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
    region: str = "us-east-1",
    payload: bytes = b"",
) -> dict[str, str]:
    """AWS SigV4, unsigned query unsupported; canonical URI encoded exactly once."""
    u = urllib.parse.urlsplit(url)
    if u.query or u.fragment or u.username or u.password:
        msg = "invalid upstream"
        raise ValueError(msg)
    now = now or datetime.datetime.now(datetime.UTC)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    day = stamp[:8]
    digest = hashlib.sha256(payload).hexdigest()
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
    """Read one bounded, uncompressed 200 body or refuse the response."""
    if response.status != 200 or response.headers.get("Content-Encoding", "identity") != "identity":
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
        """Bind the reviewed fixed origins and credentials from the environment."""
        self.http = opener()
        self.auth = os.environ["AUTH_URL"]
        if self.auth != ORIGIN + "/outpost.goauthentik.io/auth/nginx":
            msg = "fixed auth origin required"
            raise ValueError(msg)
        self.s3 = os.environ.get("S3_ENDPOINT", "http://rustfs.rustfs.svc.cluster.local:9000")
        if self.s3 != "http://rustfs.rustfs.svc.cluster.local:9000":
            msg = "fixed S3 service required"
            raise ValueError(msg)
        self.access = os.environ["S3_ACCESS_KEY"]
        self.secret = os.environ["S3_SECRET_KEY"]

    def authorized(self, cookie: str | None) -> bool:
        """Check the session cookie against the authorization endpoint."""
        return self.authorization(cookie) == 200

    def authorization(self, cookie: str | None) -> int:
        """Validate the cookie with the auth proxy and return its status code."""
        if not cookie or len(cookie) > 8192 or "\r" in cookie or "\n" in cookie:
            return 401
        request = urllib.request.Request(
            self.auth,
            headers={
                "Cookie": cookie,
                "X-Original-URL": ORIGIN + "/spi/v1/",
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": HOST,
                "X-Forwarded-Method": "GET",
            },
        )
        try:
            with self.http.open(request, timeout=5) as response:
                groups = set(response.headers.get("X-authentik-groups", "").split("|"))
                if response.status not in (200, 204):
                    return 503
                return 200 if groups & {"homelab-owner", "homelab-platform-operator"} else 403
        except (OSError, ValueError, urllib.error.URLError) as error:
            if isinstance(error, urllib.error.HTTPError):
                code = error.code
                error.close()
                return code if code in (401, 403) else 503
            return 503

    def object(self, key: str) -> bytes:
        """Fetch one signed object body from the evidence bucket."""
        url = self.s3 + "/spi-evidence/" + key
        request = urllib.request.Request(url, headers=sign("GET", url, self.access, self.secret))
        with self.http.open(request, timeout=10) as response:
            return bounded(response)

    def read(self, key: str) -> bytes:
        """Validate an immutable key against its manifest and return the body."""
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
        if not isinstance(rows, list) or len(rows) > 1000:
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
    """Map a filename to its reviewed inline preview type if one is allowlisted.

    The table above maps explicit types only: arbitrary S3 metadata cannot
    turn a download into active HTML.
    """
    suffix = (filename or "").rsplit(".", 1)[-1].lower()
    mime = PREVIEW_TYPES.get(suffix)
    return (mime, True) if mime else ("application/octet-stream", False)


def byte_range(value: str, size: int) -> tuple[int, int]:
    """Parse one reviewed suffix request into inclusive start and end offsets."""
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
    """HTTP handler serving reviewed evidence artifacts to authorized callers."""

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

    do_PUT = do_POST
    do_DELETE = do_POST
    do_OPTIONS = do_POST
    do_PATCH = do_POST

    def answer(self) -> None:
        """Authorize, route and answer one request under strict redirect rules.

        Only the fixed legacy authority may redirect, with an exact validated
        raw immutable key; queries, forwarded headers and caller hosts are
        never reflected. Authentication precedes canonical validation and
        error responses, and X-auth headers are never trusted. A browser
        click must enter SSO and return to the exact file rather than stop at
        an empty 401: its origin is never derived from caller headers, and
        object existence is never inspected before authentication.
        """
        self.close_connection = True
        self.header_timer.cancel()
        hosts = self.headers.get_all("Host", [])
        if hosts == [LEGACY_HOST]:
            if self.command not in ("GET", "HEAD"):
                self.respond(405)
                return
            try:
                target = self.raw_requestline.split()[1].decode("ascii")
                if target != self.path:
                    msg = "normalized target denied"
                    raise ValueError(msg)
                valid_key(target)
            except (ValueError, IndexError):
                self.respond(404)
                return
            self.respond(308, location=ORIGIN + target)
            return
        if hosts != [HOST]:
            self.respond(421)
            return
        cookies = self.headers.get_all("Cookie", [])
        auth_status = 401
        if len(cookies) == 1:
            reader = cast("Server", self.server).reader
            auth_status = reader.authorization(cookies[0])
        if auth_status != 200:
            if auth_status != 401:
                self.respond(auth_status)
                return
            location = None
            if self.command == "GET" and "text/html" in self.headers.get("Accept", "").lower():
                try:
                    target = self.raw_requestline.split()[1].decode("ascii")
                    if target != self.path:
                        msg = "normalized target denied"
                        raise ValueError(msg)
                    valid_key(target)
                    location = (
                        ORIGIN
                        + "/outpost.goauthentik.io/start?"
                        + urllib.parse.urlencode({"rd": ORIGIN + target})
                    )
                except (ValueError, IndexError):
                    pass
            self.respond(302 if location else 401, location=location)
            return
        if self.command not in ("GET", "HEAD"):
            self.respond(405)
            return
        try:
            raw_target = self.raw_requestline.split()[1].decode("ascii")
            if raw_target != self.path:
                msg = "normalized target denied"
                raise ValueError(msg)
            if raw_target == "/":
                self.respond(
                    200,
                    b"Socrat evidence reader. Open an artifact link from an incident issue.\n",
                )
                return
            key = valid_key(raw_target)
        except (ValueError, IndexError):
            self.respond(404)
            return
        try:
            body = cast("Server", self.server).reader.read(key)
        except (OSError, ValueError, urllib.error.URLError) as error:
            if isinstance(error, urllib.error.HTTPError):
                error.close()
            self.respond(502)
            return
        filename = key.rsplit("/", 1)[1]
        ranges = self.headers.get_all("Range", []) if self.command == "GET" else []
        if ranges:
            try:
                if len(ranges) != 1:
                    msg = "multiple ranges"
                    raise ValueError(msg)
                start, end = byte_range(ranges[0], len(body))
            except ValueError:
                self.respond(416, full_length=len(body))
                return
            self.respond(
                206,
                body[start : end + 1],
                filename,
                content_range=f"bytes {start}-{end}/{len(body)}",
            )
            return
        self.respond(200, body, filename)

    @override
    def send_error(
        self, _code: int, _message: str | None = None, _explain: str | None = None
    ) -> None:
        """Answer every parser error with an opaque 400.

        Parser and unsupported-method errors must not echo raw request lines
        or distinguish paths to unauthenticated callers.
        """
        self.close_connection = True
        self.respond(400)

    def respond(
        self,
        status: int,
        body: bytes = b"",
        filename: str | None = None,
        content_range: str | None = None,
        full_length: int | None = None,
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
            "default-src 'none'; img-src 'self' data:; media-src 'self'; "
            "object-src 'self'; style-src 'unsafe-inline'; base-uri 'none'; "
            "form-action 'none'; frame-ancestors 'none'",
        )
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(body)))
        if location:
            self.send_header("Location", location)
        if status == 405:
            self.send_header("Allow", "GET, HEAD")
        if status == 401:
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
        if full_length is not None:
            self.send_header("Content-Range", "bytes */" + str(full_length))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)


type ServerRequest = socket.socket | tuple[bytes, socket.socket]
type ClientAddress = tuple[str, int] | tuple[str, int, int, int]
type BindHost = str | bytes | bytearray
type BindAddress = tuple[BindHost, int] | tuple[BindHost, int, int, int]


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """Threaded HTTP server for the artifact reader.

    The ThreadingMixIn hook aliases above are typed for both stream and
    datagram servers.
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
        """Arm the bounded admission semaphore before binding the listener."""
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(server_address, RequestHandlerClass, bind_and_activate)

    @override
    def process_request(self, request: ServerRequest, client_address: ClientAddress) -> None:
        """Admit a request only when a connection slot is free.

        Admission is bounded: excess connections are closed without spawning
        workers.
        """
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

        Network resets and timeouts are included: they must not emit request
        context or upstream errors.
        """


if __name__ == "__main__":
    server = Server(("0.0.0.0", 8080), Handler)
    server.reader = Reader()
    server.serve_forever()
