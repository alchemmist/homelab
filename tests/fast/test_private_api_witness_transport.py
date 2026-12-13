"""The unsigned transport check must stay distinct from readiness votes."""

import socket
import ssl
from contextlib import nullcontext
from io import BytesIO
from typing import TYPE_CHECKING
from unittest.mock import Mock, call

import pytest

from tools.private_api_dns import witness_transport as wire
from tools.private_api_dns.shadow import NAME
from tools.private_api_dns.stage_leaf import BACKENDS

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    "bad",
    [
        b"302 Redirect\r\nContent-Length: 2\r\n\r\nCA",
        b"200 OK\r\nContent-Length: 2\r\n\r\nXX",
        b"200 OK\r\nContent-Length: 2\r\n\r\nC",
        b"200 OK\r\nContent-Length: 3\r\n\r\nCA!",
        b"200 OK\r\nContent-Length: 2\r\nContent-Length: 2\r\n\r\nCA",
        b"200 OK\r\nContent-Length: 2\r\nTransfer-Encoding: chunked\r\n\r\nCA",
    ],
)
def test_backend_results_are_independent(
    tmp_path: "Path", monkeypatch: pytest.MonkeyPatch, bad: bytes
) -> None:
    """Keep hostname verification and never report a partial round as complete."""
    (tmp_path / "cluster-ca.pem").write_bytes(b"CA")
    ctx = Mock()
    tls = Mock()
    tls.makefile.side_effect = [
        BytesIO(b"HTTP/1.1 " + bad),
        BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nCA"),
    ]
    ctx.wrap_socket.side_effect = [
        ssl.SSLCertVerificationError(),
        nullcontext(tls),
        nullcontext(tls),
    ]
    connect = Mock(return_value=nullcontext("raw"))
    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(wire, "server_context", lambda _: ctx)
    assert list(wire.preflight(tmp_path).values()) == [False, False, True]
    assert connect.call_args_list == [call((ip, 6443), timeout=4) for ip in BACKENDS]
    assert ctx.wrap_socket.call_args_list == [call("raw", server_hostname=NAME)] * 3
    ctx.load_cert_chain.assert_not_called()
    assert (
        tls.sendall.call_args_list
        == [
            call(
                b"GET /cacerts HTTP/1.1\r\nHost: api.socrat.alchemmist.xyz:6443\r\n"
                b"Connection: close\r\n\r\n"
            )
        ]
        * 2
    )
