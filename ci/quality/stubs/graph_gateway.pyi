"""Typed surface of the container-image top-level import of `graph_gateway.py`."""

import http.server
import socket


def secret(path: str) -> str: ...


def expire(sock: socket.socket) -> None: ...


class Server(http.server.ThreadingHTTPServer):
    def __init__(
        self,
        address: tuple[str, int],
        renderer: object,
        tokens: dict[str, str],
    ) -> None: ...


class Handler(http.server.BaseHTTPRequestHandler): ...


def main() -> None: ...
