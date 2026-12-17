"""Transfer a single stopped tree over a bounded, mutually authenticated TLS stream."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, cast

from .channel import TIMEOUT, Peer
from .cold_budget import Meter, Window
from .cold_tree import digest, receive, require

if TYPE_CHECKING:
    import socket
    import ssl
    from collections.abc import Callable
    from pathlib import Path
    from typing import BinaryIO


def _bind(stream: ssl.SSLSocket, peer: Peer, *, sender: bool) -> None:
    peer.authenticate(stream)
    require(valid=stream.version() == "TLSv1.3" and not stream.session_reused)
    run = peer.run_id.encode("ascii") + b"\n"
    request = b"cold-tree-v1 source " + run
    response = b"cold-tree-v1 destination " + run
    expected = response if sender else request
    if sender:
        stream.sendall(request)
    deadline = time.monotonic() + TIMEOUT
    offset = 0
    while offset < len(expected):
        remaining = deadline - time.monotonic()
        require(valid=remaining > 0)
        stream.settimeout(remaining)
        part = stream.recv(len(expected) - offset)
        require(valid=bool(part) and expected.startswith(part, offset))
        offset += len(part)
    stream.settimeout(TIMEOUT)
    if not sender:
        stream.sendall(response)


def send_tree(
    connection: socket.socket,
    destination: Peer,
    hostname: str,
    root: Path,
    guard: Callable[[], bool],
    *,
    cutoff: int,
    mib_per_second: int,
) -> str:
    """Consume a connected socket, returning the source hash, not restore acceptance."""
    with connection:
        guard = Window(guard, cutoff)
        require(valid=destination.tls.check_hostname and guard() is True)
        connection.settimeout(TIMEOUT)
        with destination.tls.wrap_socket(
            connection, server_hostname=hostname, suppress_ragged_eofs=False
        ) as stream:
            _bind(stream, destination, sender=True)
            with stream.makefile("wb", buffering=0) as writer:
                meter = Meter(cast("BinaryIO", writer), guard, mib_per_second)
                receipt = digest(root, guard, cast("BinaryIO", meter))
            stream.unwrap().close()
            require(valid=guard() is True)
            return receipt


def receive_tree(
    connection: socket.socket, source: Peer, root: Path, guard: Callable[[], bool], *, cutoff: int
) -> str:
    """Require both run identities and TLS close notification before full local readback."""
    with connection:
        guard = Window(guard, cutoff)
        require(valid=guard() is True)
        connection.settimeout(TIMEOUT)
        with source.tls.wrap_socket(
            connection, server_side=True, suppress_ragged_eofs=False
        ) as stream:
            _bind(stream, source, sender=False)

            def finish() -> None:
                stream.unwrap().close()

            with stream.makefile("rb") as reader:
                return receive(root, cast("BinaryIO", reader), guard, end_stream=finish)
