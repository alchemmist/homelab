"""Use actual loopback TLS connections and disposable identities for the bulk stream."""

import os
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from scripts.thanos_migration.channel import Peer
from scripts.thanos_migration.cold_channel import receive_tree, send_tree
from scripts.thanos_migration.cold_tree import CHUNK, digest
from tests.medium.test_thanos_channel import HOST, peers


@pytest.mark.parametrize(
    "case",
    [
        "success",
        "sender-pin",
        "receiver-pin",
        "run",
        "sender-revoked",
        "receiver-revoked",
        "wrong-host",
    ],
)
def test_channel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    if not hasattr(os, "listxattr"):
        monkeypatch.setattr(os, "listxattr", lambda *args, **kwargs: [], raising=False)
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.mkdir()
    source.chmod(0o755)
    file = source / "payload"
    file.write_bytes(b"1234" * CHUNK)
    file.chmod(0o644)
    server, client = peers(tmp_path)
    if case == "sender-pin":
        server = Peer("batch", server.tls, "0" * 64)
    if case == "receiver-pin":
        client = Peer("batch", client.tls, "0" * 64)
    if case == "run":
        client = Peer("unrelated", client.tls, client.fingerprint)
    host = "wrong.invalid" if case == "wrong-host" else HOST

    def accept() -> str:
        connection, _ = listener.accept()
        return receive_tree(
            connection,
            server,
            target,
            lambda: case != "receiver-revoked",
            cutoff=int(time.time()) + 30,
        )

    with socket.socket() as listener, ThreadPoolExecutor(max_workers=1) as pool:
        listener.bind((HOST, 0))
        listener.settimeout(6)
        listener.listen(1)
        pending = pool.submit(accept)
        with socket.create_connection(listener.getsockname(), timeout=5) as connection:

            def send() -> str:
                return send_tree(
                    connection,
                    client,
                    host,
                    source,
                    lambda: case != "sender-revoked",
                    cutoff=int(time.time()) + 30,
                    mib_per_second=8,
                )

            if case == "success":
                assert send() == pending.result(timeout=7) == digest(source, lambda: True)
                assert file.read_bytes() == (target / "payload").read_bytes()
            else:
                with pytest.raises((ValueError, OSError)):
                    send()
                with pytest.raises((ValueError, OSError)):
                    pending.result(timeout=7)
                assert not target.exists()


def test_valid_payload_without_tls_shutdown_is_not_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    import ssl

    from scripts.thanos_migration.cold_channel import _bind

    if not hasattr(os, "listxattr"):
        monkeypatch.setattr(os, "listxattr", lambda *args, **kwargs: [], raising=False)
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.mkdir()
    source.chmod(0o755)
    file = source / "payload"
    file.write_bytes(b"complete")
    file.chmod(0o644)
    payload = io.BytesIO()
    digest(source, lambda: True, payload)
    server, client = peers(tmp_path)
    with socket.socket() as listener, ThreadPoolExecutor(max_workers=1) as pool:
        listener.bind((HOST, 0))
        listener.settimeout(6)
        listener.listen(1)
        with socket.create_connection(listener.getsockname(), timeout=5) as connection:
            incoming, _ = listener.accept()
            pending = pool.submit(
                receive_tree, incoming, server, target, lambda: True, cutoff=int(time.time()) + 30
            )
            with client.tls.wrap_socket(connection, server_hostname=HOST) as stream:
                _bind(stream, client, sender=True)
                stream.sendall(payload.getvalue())
            with pytest.raises(ssl.SSLEOFError):
                pending.result(timeout=7)
    assert (target / "payload").read_bytes() == b"complete"
