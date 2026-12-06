"""Private Reader failure classification; offline fixtures only."""

import http.client
import threading
import unittest
from typing import ClassVar, Never
from unittest.mock import patch

from tests.medium.test_rustfs_gateway import BASE, g

OFFLINE_AUTHORIZATION_STATUS = 503
EMPTY_COOKIE_AUTHORIZATION_STATUS = 401


class PrivateAuth(unittest.TestCase):
    """Verify RustFS private auth fails closed for bad tokens."""

    def test_auth_results_are_fail_closed(self) -> None:
        reader = object.__new__(g.Reader)
        reader.auth = g.ORIGIN + "/outpost.goauthentik.io/auth/nginx"

        class Response:
            def __init__(self, status: int) -> None:
                self.status = status
                self.headers = {"X-authentik-groups": "homelab-owner"}

        class Connection:
            def __init__(self) -> None:
                self.outcome: int | BaseException = 0

            def close(self) -> None:
                """Keep the offline stub connection inert."""

            def request(self, *_args: object, **_kwargs: object) -> None:
                """Record nothing; the stub answers from getresponse."""

            def getresponse(self) -> Response:
                if isinstance(self.outcome, BaseException):
                    raise self.outcome
                return Response(self.outcome)

        connection = Connection()
        with patch.object(g, "HTTPSConnection", lambda *_args, **_kwargs: connection):
            for code, expected in [(401, 401), (403, 403), (500, 503)]:
                connection.outcome = code
                assert reader.authorization("fixture") == expected
            connection.outcome = OSError("offline")
            assert reader.authorization("fixture") == OFFLINE_AUTHORIZATION_STATUS
            assert reader.authorization("") == EMPTY_COOKIE_AUTHORIZATION_STATUS

    def test_denied_and_unavailable_never_loop_or_read(self) -> None:
        class Reader:
            status: ClassVar[int] = 403
            calls: ClassVar[list[str]] = []

            def authorization(self, _cookie: object) -> int:
                """Answer with the scripted denial status."""
                return self.status

            def read(self, key: object) -> Never:
                """Prove that unauthorized callers never reach the bucket."""
                assert isinstance(key, str)
                self.calls.append(key)
                msg = "unauthorized object read"
                raise AssertionError(msg)

        reader = Reader()
        server = g.http.server.HTTPServer(("127.0.0.1", 0), g.Handler)
        server.reader = reader
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            for code in (403, 503):
                type(reader).status = code
                host, port = server.server_address
                conn = http.client.HTTPConnection(host, port, timeout=2)
                conn.request(
                    "GET",
                    BASE + "manifest.json",
                    headers={
                        "Host": g.HOST,
                        "Cookie": "fixture",
                        "Accept": "text/html",
                        "X-authentik-groups": "homelab-owner",
                    },
                )
                response = conn.getresponse()
                body = response.read()
                assert response.status == code
                assert response.getheader("Location") is None
                assert response.getheader("Cache-Control") == "no-store"
                assert body == b""
                conn.close()
            assert reader.calls == []
        finally:
            server.shutdown()
            server.server_close()
            worker.join()
