import http.client
from io import BytesIO

import pytest

from tools.private_api_dns.witness_probe import ready_response


class Wire:
    def __init__(self, data):
        self.data = data

    def makefile(self, mode):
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
def test_only_complete_ready_response(headers, body, expected):
    with http.client.HTTPResponse(Wire(b"HTTP/1.1 200 OK\r\n" + headers + b"\r\n" + body)) as res:
        res.begin()
        assert ready_response(res) is expected
