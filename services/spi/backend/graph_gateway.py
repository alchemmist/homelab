"""Standalone graph gateway role. No SPI queue/model/S3 credentials required."""

import contextlib
import hashlib
import hmac
import http.server
import json
import os
import pathlib
import socket
import stat
import struct
import threading
from typing import TYPE_CHECKING, cast, override

if TYPE_CHECKING:
    from services.spi.backend.graph_contract import (
        GraphError,
        _object,
        canonical,
        parse_annotation,
        resolve,
    )
else:
    from graph_contract import GraphError, _object, canonical, parse_annotation, resolve
if TYPE_CHECKING:
    from services.spi.backend.graph_renderer import MAX_REQUEST_BYTES, Renderer
else:
    from graph_renderer import MAX_REQUEST_BYTES, Renderer

if TYPE_CHECKING:
    from _socket import _RetAddress
    from collections.abc import Mapping
    from socketserver import _RequestType


SECRET_MAX_BYTES = 4096
SECRET_MIN_CHARS = 16
PRINTABLE_MIN_ASCII = 33
PRINTABLE_MAX_ASCII = 126
AUTHORIZATION_MAX_CHARS = 4103
POLICY_MAX_BYTES = 65536


def secret(path: str) -> str:
    """Load one root-owned fixed-mount secret under the reviewed constraints."""
    with pathlib.Path(path).open("rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_mode & 0o027
            or info.st_uid not in (0, os.getuid())
            or info.st_size > SECRET_MAX_BYTES
        ):
            msg = "GRAPH_CONFIGURATION_INVALID"
            raise ValueError(msg)
        value = stream.read(SECRET_MAX_BYTES + 1).decode("ascii").strip()
    if not SECRET_MIN_CHARS <= len(value) <= SECRET_MAX_BYTES or any(
        ord(c) < PRINTABLE_MIN_ASCII or ord(c) > PRINTABLE_MAX_ASCII for c in value
    ):
        msg = "GRAPH_CONFIGURATION_INVALID"
        raise ValueError(msg)
    return value


class Server(http.server.ThreadingHTTPServer):
    """Threaded gateway server with a reviewed renderer and two token identities."""

    daemon_threads = True
    allow_reuse_address = True

    renderer: Renderer

    def __init__(
        self, address: tuple[str, int], renderer: Renderer, tokens: dict[str, str]
    ) -> None:
        """Bind the reviewed renderer and the two pinned caller identities."""
        if set(tokens) != {"telegram", "spi"} or tokens["telegram"] == tokens["spi"]:
            msg = "GRAPH_CONFIGURATION_INVALID"
            raise ValueError(msg)
        self.renderer = renderer
        self.identities = {k: hashlib.sha256(v.encode()).digest() for k, v in tokens.items()}
        self.slots = threading.BoundedSemaphore(8)
        super().__init__(address, Handler)

    @override
    def process_request(self, request: "_RequestType", client_address: "_RetAddress") -> None:
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    @override
    def process_request_thread(
        self, request: "_RequestType", client_address: "_RetAddress"
    ) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    @override
    def handle_error(self, request: "_RequestType", client_address: "_RetAddress") -> None:
        """Log nothing: no request/credential-bearing traceback logging."""


def expire(sock: socket.socket) -> None:
    """Force an expired connection to close without raising on dead sockets."""
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


class Handler(http.server.BaseHTTPRequestHandler):
    """Unauthenticated-framework request handler; every reply is reviewed."""

    protocol_version = "HTTP/1.0"

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass

    @override
    def handle(self) -> None:
        self.connection.settimeout(5)
        timer = threading.Timer(25, expire, (self.connection,))
        timer.daemon = True
        timer.start()
        try:
            super().handle()
        finally:
            timer.cancel()

    def reply(
        self,
        status: int,
        data: bytes,
        mime: str = "application/json",
        extra: dict[str, str] | None = None,
    ) -> None:
        """Write one exact, no-store, connection-closing reply."""
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True

    def do_GET(self) -> None:
        """Answer only the unauthenticated readiness probe."""
        if self.path == "/healthz":
            self.reply(200, b'{"status":"ok"}')
        else:
            self.reply(404, b'{"code":"NOT_FOUND"}')

    def do_POST(self) -> None:
        """Render exactly one reviewed and authenticated graph request."""
        if self.path not in ("/v1/render", "/v1/primary"):
            self.reply(404, b'{"code":"NOT_FOUND"}')
            return
        auths = self.headers.get_all("Authorization") or []
        auth = auths[0] if len(auths) == 1 else ""
        if not auth.startswith("Bearer ") or len(auth) > AUTHORIZATION_MAX_CHARS:
            self.reply(401, b'{"code":"UNAUTHORIZED"}')
            return
        digest = hashlib.sha256(auth[7:].encode()).digest()
        caller = None
        srv = cast("Server", self.server)
        for name, expected in srv.identities.items():
            if hmac.compare_digest(digest, expected):
                caller = name
        if caller is None:
            self.reply(401, b'{"code":"UNAUTHORIZED"}')
            return
        lengths = self.headers.get_all("Content-Length") or []
        try:
            request = self._load_request(lengths[0])
            result, meta = srv.renderer.render(
                cast("Mapping[str, object]", request),
                caller=caller,
                seconds=15 if caller == "telegram" else 20,
            )
            metadata = cast("dict[str, object]", json.loads(meta))
            headers = cast(
                "dict[str, str]",
                {
                    "X-Content-SHA256": metadata["sha256"],
                    "X-Render-Digest": metadata["render_digest"],
                    "X-Graph-From": str(metadata["from_ms"]),
                    "X-Graph-To": str(metadata["to_ms"]),
                    "X-Graph-Mode": metadata["mode"],
                },
            )
            self.reply(200, result, "image/png", headers)
        except (GraphError, ValueError, RecursionError, UnicodeError) as exc:
            code = exc.code if isinstance(exc, GraphError) else "INVALID_SPEC"
            status = 503 if code in ("BUSY", "RENDER_TIMEOUT", "RENDER_FAILED") else 422
            self.reply(status, canonical({"code": code}).encode("ascii"))

    def _load_request(self, content_length: str) -> object:
        """Read and reduce one body according to the reviewed request contract."""
        lengths = self.headers.get_all("Content-Length") or []
        if (
            self.headers.get("Transfer-Encoding") is not None
            or len(lengths) != 1
            or not lengths[0].isascii()
            or not lengths[0].isdigit()
            or not 0 < int(lengths[0]) <= MAX_REQUEST_BYTES
            or self.headers.get_content_type() != "application/json"
        ):
            raise GraphError
        data = self.rfile.read(int(content_length))
        if len(data) != int(content_length):
            raise GraphError
        request = json.loads(data, object_pairs_hook=_object)
        if self.path == "/v1/primary":
            if not isinstance(request, dict) or set(request) != {
                "annotation",
                "labels",
                "starts_at",
                "ends_at",
                "status",
                "observed_at",
            }:
                raise GraphError
            specs = parse_annotation(request["annotation"])
            if not specs:
                msg = "MISSING_GRAPH"
                raise GraphError(msg)
            request = resolve(
                specs[0],
                request["labels"],
                starts_at=request["starts_at"],
                observed_at=request["observed_at"],
                ends_at=request["ends_at"],
                status=request["status"],
                purpose="telegram",
            )
        return request


def main() -> None:
    """Serve the reviewed graph rendering contract from its fixed container mounts.

    Fixed mounts only: no ambient credentials and no
    caller-selected policy or network origin; the IPv4
    wildcard listen (INADDR_ANY) is the reviewed
    container-wide interface bind.
    """
    policy_path = pathlib.Path("/graph-policy/panels.json")
    if policy_path.stat().st_size > POLICY_MAX_BYTES:
        msg = "GRAPH_CONFIGURATION_INVALID"
        raise ValueError(msg)
    policy = json.loads(policy_path.read_bytes(), object_pairs_hook=_object)
    tokens = {name: secret("/graph-secrets/" + name) for name in ("telegram", "spi")}
    renderer = Renderer(secret("/graph-secrets/grafana"), policy)
    listen_all = socket.inet_ntoa(struct.pack("!L", socket.INADDR_ANY))
    Server((listen_all, 8080), renderer, tokens).serve_forever()


if __name__ == "__main__":
    main()
