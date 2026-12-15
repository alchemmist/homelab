"""Exercise the fixed bootstrap TLS diagnostic without real DNS or sockets."""

import socket
import ssl
from unittest.mock import MagicMock, patch

import pytest

from scripts import service_vpn_bootstrap as check


def _answer(ip: str) -> tuple[int, int, int, str, tuple[str, int]]:
    return socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)


@pytest.mark.parametrize("addresses", [[], ["192.0.2.1"], [check.ADDRESS, "192.0.2.1"]])
def test_never_connect_to_unexpected_dns(addresses: list[str]) -> None:
    with (
        patch.object(socket, "getaddrinfo", return_value=list(map(_answer, addresses))),
        patch.object(socket, "socket") as transport,
    ):
        assert check.probe()["outcome"] == "unexpected_ipv4"
        transport.assert_not_called()


@pytest.mark.parametrize(
    "outcome",
    [
        "dns_error",
        "trust_store_error",
        "tcp_timeout",
        "tls_timeout",
        "tls_error",
        "certificate_rejected",
        "verified_tls",
    ],
)
def test_only_verified_handshake_succeeds(outcome: str) -> None:
    with (
        patch.object(socket, "getaddrinfo", return_value=[_answer(check.ADDRESS)]) as resolve,
        patch.object(socket, "socket") as transport,
        patch.object(ssl, "SSLContext") as factory,
    ):
        stream = transport.return_value.__enter__.return_value
        context = factory.return_value
        phases: dict[str, tuple[MagicMock, OSError]] = {
            "dns_error": (resolve, socket.gaierror("private")),
            "trust_store_error": (context.load_default_certs, OSError("private")),
            "tcp_timeout": (stream.connect, TimeoutError("private")),
            "tls_timeout": (context.wrap_socket, TimeoutError("private")),
            "tls_error": (context.wrap_socket, ssl.SSLError("private")),
            "certificate_rejected": (context.wrap_socket, ssl.SSLCertVerificationError("private")),
        }
        if outcome in phases:
            operation, failure = phases[outcome]
            operation.side_effect = failure
        result = check.probe()
        assert result["outcome"] == outcome
        assert "private" not in str(result)
        assert ("tls_ms" in result) == (outcome == "verified_tls")
        if outcome in ("dns_error", "trust_store_error", "tcp_timeout"):
            context.wrap_socket.assert_not_called()
        else:
            factory.assert_called_once_with(ssl.PROTOCOL_TLS_CLIENT)
            context.load_default_certs.assert_called_once_with()
            stream.connect.assert_called_once_with((check.ADDRESS, 443))
            context.wrap_socket.assert_called_once_with(stream, server_hostname=check.HOST)
            assert "tcp_ms" in result
            assert not context.wrap_socket.return_value.__enter__.return_value.method_calls
