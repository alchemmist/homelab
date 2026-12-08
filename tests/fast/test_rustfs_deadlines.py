"""Real loopback trickle regressions; never contacts deployed services."""

import contextlib
import socket
import threading
import time
import unittest
from typing import TYPE_CHECKING, override
from unittest.mock import patch

import pytest

from tests.medium.test_rustfs_gateway import g

if TYPE_CHECKING:
    import socketserver

    HandlerBase = socketserver.BaseRequestHandler
else:
    HandlerBase = g.Handler

ELAPSED_UPPER_BOUND = 0.9
RUSTFS_HOST = "rustfs.socrat.alchemmist.xyz"


def _await_slot(slots: "threading.BoundedSemaphore") -> None:
    """Fail unless the bounded slot was returned well before the deadline."""
    until = time.monotonic() + 0.5
    while time.monotonic() < until:
        if slots.acquire(blocking=False):
            slots.release()
            return
        time.sleep(0.01)
    message = "slot not returned before deadline"
    raise AssertionError(message)


class Deadlines(unittest.TestCase):
    """Verify RustFS header deadlines and recovery handling."""

    def test_trickled_header_and_recovery(self) -> None:
        with patch.object(g, "HEADER_SECONDS", 0.3):
            server = g.Server(("127.0.0.1", 0), g.Handler)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                s = socket.create_connection(server.server_address)
                s.settimeout(1)
                s.sendall(b"GET / HTTP/1.1\r\nX: ")
                start = time.monotonic()
                for _ in range(12):
                    try:
                        s.sendall(b"a")
                    except OSError:
                        break
                    time.sleep(0.05)
                with contextlib.suppress(ConnectionResetError):
                    assert s.recv(1024) == b""
                assert time.monotonic() - start < ELAPSED_UPPER_BOUND
                s.close()
                with socket.create_connection(server.server_address) as c:
                    c.settimeout(1)
                    c.sendall(b"GET / HTTP/1.0\r\nHost: rustfs.socrat.alchemmist.xyz\r\n\r\n")
                    assert b"401" in c.recv(4096)
            finally:
                server.shutdown()
                server.server_close()
                t.join()

    def test_trickled_upstream_headers_and_body(self) -> None:
        for headers in (True, False):
            with (
                self.subTest(headers=headers),
                patch.object(g, "UPSTREAM_SECONDS", 0.3),
            ):
                listener = socket.socket()
                listener.bind(("127.0.0.1", 0))
                listener.listen()

                def peer(listener: socket.socket = listener, *, headers: bool = headers) -> None:
                    c, _ = listener.accept()
                    with c:
                        c.recv(4096)
                        try:
                            if not headers:
                                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n")
                            else:
                                c.sendall(b"HTTP/1.1 200 OK\r\nX: ")
                            for _ in range(30):
                                c.sendall(b"a")
                                time.sleep(0.05)
                        except OSError:
                            pass

                t = threading.Thread(target=peer, daemon=True)
                t.start()
                start = time.monotonic()
                try:
                    with (
                        pytest.raises((OSError, ValueError)),
                        g.opener().open(
                            f"http://127.0.0.1:{listener.getsockname()[1]}/",
                            timeout=1,
                        ) as response,
                    ):
                        g.bounded(response)
                    assert time.monotonic() - start < ELAPSED_UPPER_BOUND
                finally:
                    listener.close()
                    t.join(2)

    def test_connection_close_body_deadline_and_worker_recovery(self) -> None:
        """Verify connection close, body deadline and worker recovery.

        A second connection proves the bounded slot was
        returned, not merely that a client-side watchdog
        closed a socket.
        """
        for version in ("HTTP/1.1", "HTTP/1.0"):
            with (
                self.subTest(version=version),
                patch.object(g, "UPSTREAM_SECONDS", 0.25),
                patch.object(g, "MAX_CONNECTIONS", 1),
            ):
                listener = socket.socket()
                listener.bind(("127.0.0.1", 0))
                listener.listen()
                url = f"http://127.0.0.1:{listener.getsockname()[1]}/"

                def peer(listener: socket.socket = listener, version: str = version) -> None:
                    c, _ = listener.accept()
                    with c:
                        c.recv(4096)
                        try:
                            c.sendall(
                                (
                                    version
                                    + " 200 OK\r\nConnection: close\r\nContent-Length: 30\r\n\r\n"
                                ).encode()
                            )
                            for _ in range(30):
                                c.sendall(b"a")
                                time.sleep(0.06)
                        except OSError:
                            pass

                t = threading.Thread(target=peer, daemon=True)
                t.start()

                class Reader:
                    def authorization(self, cookie: object) -> int:
                        return 200 if cookie else 401

                    def read(self, _key: object, url: str = url) -> object:
                        with g.opener().open(url, timeout=1) as response:
                            return g.bounded(response)

                server = g.Server(("127.0.0.1", 0), g.Handler)
                server.reader = Reader()
                serving = threading.Thread(target=server.serve_forever, daemon=True)
                serving.start()
                try:
                    start = time.monotonic()
                    with socket.create_connection(server.server_address) as c:
                        c.settimeout(1)
                        c.sendall(
                            (
                                f"GET /spi/v1/{'a' * 64}/{'b' * 64}/manifest.json HTTP/1.0\r\n"
                                f"Host: {RUSTFS_HOST}\r\nCookie: fixture\r\n\r\n"
                            ).encode()
                        )
                        assert b"502" in c.recv(4096)
                    assert time.monotonic() - start < ELAPSED_UPPER_BOUND
                    _await_slot(server.slots)
                    with socket.create_connection(server.server_address) as c:
                        c.settimeout(1)
                        c.sendall(f"GET / HTTP/1.0\r\nHost: {RUSTFS_HOST}\r\n\r\n".encode())
                        assert b"401" in c.recv(4096)
                finally:
                    listener.close()
                    t.join(2)
                    server.shutdown()
                    server.server_close()
                    serving.join()

    def test_response_close_cancels_upstream_timer(self) -> None:
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()

        def peer() -> None:
            c, _ = listener.accept()
            with c:
                c.recv(4096)
                c.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 1\r\n\r\na")

        t = threading.Thread(target=peer, daemon=True)
        t.start()
        try:
            response = g.opener().open(f"http://127.0.0.1:{listener.getsockname()[1]}/", timeout=1)
            timer = response.deadline_timer
            assert not timer.finished.is_set()
            assert g.bounded(response) == b"a"
            response.close()
            assert timer.finished.is_set()
        finally:
            listener.close()
            t.join(2)

    def test_response_write_deadline_releases_worker(self) -> None:
        class Handler(HandlerBase):
            @override
            def setup(self) -> None:
                self.request.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1024)
                super().setup()

        class Reader:
            def authorization(self, _cookie: object) -> int:
                return 200

            def read(self, _key: object) -> object:
                return b"x" * g.MAX_BYTES

        with (
            patch.object(g, "REQUEST_SECONDS", 0.3),
            patch.object(g, "MAX_CONNECTIONS", 1),
        ):
            server = g.Server(("127.0.0.1", 0), Handler)
            server.reader = Reader()
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            c = socket.socket()
            c.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
            try:
                c.connect(server.server_address)
                c.sendall(
                    (
                        f"GET /spi/v1/{'a' * 64}/{'b' * 64}/manifest.json HTTP/1.0\r\n"
                        f"Host: {RUSTFS_HOST}\r\nCookie: valid\r\n\r\n"
                    ).encode()
                )
                time.sleep(0.6)
                assert server.slots.acquire(blocking=False)
                server.slots.release()
            finally:
                c.close()
                server.shutdown()
                server.server_close()
                t.join()
