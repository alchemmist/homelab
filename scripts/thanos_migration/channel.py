"""Exchange one run-bound S5 grant over a fresh, mutually authenticated TLS connection."""

from __future__ import annotations

import hashlib
import json
import re
import socket
import ssl
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .grants import TTL_SECONDS
from .source import WORKSHOP_BUCKET
from .stage import KEY_PATTERN
from .transport import BAD_GRANT, validated_target

if TYPE_CHECKING:
    from collections.abc import Callable

FRAME_LIMIT = 8192
HEADER_BYTES = 4
TIMEOUT = 5
DENIED = "grant exchange denied"


@dataclass(frozen=True)
class Peer:
    """Pin a dedicated peer leaf certificate in addition to normal CA validation."""

    run_id: str
    tls: ssl.SSLContext
    fingerprint: str

    def __post_init__(self) -> None:
        """Require verified TLS, a nonempty run identity and a SHA-256 leaf pin."""
        if (
            not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", self.run_id)
            or not re.fullmatch(r"[a-f0-9]{64}", self.fingerprint)
            or self.tls.verify_mode != ssl.CERT_REQUIRED
            or self.tls.keylog_filename
        ):
            raise ValueError(DENIED)

    def authenticate(self, stream: ssl.SSLSocket) -> None:
        """Reject an unexpected peer before exchanging any application bytes."""
        cert = stream.getpeercert(binary_form=True)
        if (
            stream.context.verify_mode != ssl.CERT_REQUIRED
            or stream.context.keylog_filename
            or not cert
            or hashlib.sha256(cert).hexdigest() != self.fingerprint
        ):
            raise ValueError(DENIED)


def _send(stream: ssl.SSLSocket, data: bytes) -> None:
    if not 0 < len(data) <= FRAME_LIMIT:
        raise ValueError(DENIED)
    stream.sendall(len(data).to_bytes(HEADER_BYTES) + data)


def _receive(stream: ssl.SSLSocket) -> bytes:
    deadline = time.monotonic() + TIMEOUT

    def exact(size: int) -> bytes:
        if not 0 < size <= FRAME_LIMIT:
            raise ValueError(DENIED)
        data = bytearray()
        while len(data) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(DENIED)
            stream.settimeout(remaining)
            chunk = stream.recv(size - len(data))
            if not chunk:
                raise ValueError(DENIED)
            data.extend(chunk)
        return bytes(data)

    return exact(int.from_bytes(exact(HEADER_BYTES)))


def _request(run: str, method: str, key: str, headers: object) -> bytes:
    if (
        method not in ("GET", "PUT")
        or not re.fullmatch(KEY_PATTERN, key)
        or not isinstance(headers, dict)
        or not all(isinstance(value, str) for value in headers.values())
    ):
        raise ValueError(DENIED)
    return json.dumps([run, method, key, headers], sort_keys=True, separators=(",", ":")).encode()


def serve_one(
    connection: socket.socket, worker: Peer, issue: Callable[[str, str, dict[str, str]], str]
) -> bool:
    """Consume one accepted socket. Close silently on denial; never log grant material."""
    with connection:
        try:
            connection.settimeout(TIMEOUT)
            with worker.tls.wrap_socket(connection, server_side=True) as stream:
                worker.authenticate(stream)
                data = _receive(stream)
                run, method, key, headers = json.loads(data)
                if run != worker.run_id or data != _request(run, method, key, headers):
                    return False
                _send(stream, issue(method, key, headers).encode("ascii"))
                return True
        except (OSError, ValueError, TypeError, RuntimeError, KeyError):
            return False


@dataclass(frozen=True)
class RemoteGrant:
    """Worker-side ScopedDestination callback without signer or approval access."""

    issuer: Peer
    host: str
    port: int

    def __call__(self, method: str, key: str, headers: dict[str, str]) -> str:
        """Request once, with hostname verification and the issuer's shorter TTL bound."""
        if not self.issuer.tls.check_hostname:
            raise ValueError(BAD_GRANT)
        try:
            data = _request(self.issuer.run_id, method, key, headers)
            with (
                socket.create_connection((self.host, self.port), timeout=TIMEOUT) as sock,
                self.issuer.tls.wrap_socket(sock, server_hostname=self.host) as stream,
            ):
                self.issuer.authenticate(stream)
                _send(stream, data)
                url = _receive(stream).decode("ascii")
                validated_target(url, f"/{WORKSHOP_BUCKET}/{key}", headers, ttl_limit=TTL_SECONDS)
                return url
        except (OSError, ValueError, TypeError, RuntimeError, KeyError):
            raise ValueError(BAD_GRANT) from None
