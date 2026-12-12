"""Framing checks for the witness probe's readiness response."""

import http.client
from io import BytesIO
from typing import TYPE_CHECKING, cast

import pytest

from tools.private_api_dns.witness_probe import ready_response

if TYPE_CHECKING:
    import socket


class Wire:
    """Minimal HTTP wire handing one canned raw response blob to http.client."""

    def __init__(self, data: bytes) -> None:
        """Store the raw response bytes the socket wrapper will replay."""
        self.data = data

    def makefile(self, _mode: str) -> BytesIO:
        return BytesIO(self.data)


@pytest.mark.parametrize(
    ("headers", "body", "expected"),
    [
        (b"Content-Length: 2\r\n", b"ok", True),
        (b"", b"ok", True),
        (b"Transfer-Encoding: chunked\r\n", b"2\r\nok\r\n0\r\n\r\n", True),
        (b"Content-Length: 3\r\n", b"ok", False),
        (b"Content-Length: 2\r\nContent-Length: 3\r\n", b"ok", False),
        (b"Transfer-Encoding: chunked\r\nContent-Length: 2\r\n", b"2\r\nok\r\n0\r\n\r\n", False),
        (b"", b"ok!", False),
    ],
)
def test_only_complete_ready_response(headers: bytes, body: bytes, *, expected: bool) -> None:
    """Only a complete ready response passes the probe's framing guard."""
    with http.client.HTTPResponse(
        cast(
            "socket.socket", cast("object", Wire(b"HTTP/1.1 200 OK\r\n" + headers + b"\r\n" + body))
        )
    ) as res:
        res.begin()
        assert ready_response(res) is expected
