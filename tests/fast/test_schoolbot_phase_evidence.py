"""Offline discrimination of backend content from transport failures."""

import io
import socket
from collections.abc import Iterator
from typing import Self

import pytest

from ci.quality import schoolbot_phase_probe as probe


@pytest.mark.parametrize("body", [b"not-json", b'{"ok":false,"ok":true}', b'{"ok":true}'])
def test_backend_content_is_not_a_transport_failure(
    monkeypatch: pytest.MonkeyPatch, body: bytes
) -> None:
    """Backend-reachable but invalid responses are content failures, not transport."""

    class Sock:
        def __enter__(self) -> Self:
            """Return this socket as its own context manager."""
            return self

        def __exit__(
            self,
            _exc_type: object,
            _exc_value: object,
            _traceback: object,
        ) -> None:
            """Consume the context exit arguments."""

        def settimeout(self, _timeout: object) -> None:
            """Consume the requested timeout."""

        def connect(self, _dest: object) -> None:
            """Consume the connect destination."""

        def sendall(self, _request: object) -> None:
            """Consume the request bytes."""

        def makefile(self, *_args: object) -> Iterator[bytes]:
            """Serve one canned HTTP response carrying the parameterized body."""
            return io.BytesIO(
                b"HTTP/1.0 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                + str(len(body)).encode()
                + b"\r\n\r\n"
                + body
            )

    def _socket(*_args: object) -> Sock:
        return Sock()

    monkeypatch.setattr(socket, "socket", _socket)
    result = probe.sample("numeric", "10.43.0.1")
    assert result["outcome"] == ("healthy" if body == b'{"ok":true}' else "invalid-health")
    assert "body_ms" in result
    assert "dns_ms" not in result
