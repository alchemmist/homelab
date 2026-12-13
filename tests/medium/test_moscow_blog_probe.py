"""Offline contracts for the private HTTPS acceptance client."""

import importlib.util
from pathlib import Path
from unittest.mock import patch

import pytest

PATH = Path(__file__).resolve().parents[2] / "scripts/check-moscow-private-blog.py"
SPEC = importlib.util.spec_from_file_location("moscow_blog_probe", PATH)
assert SPEC is not None
assert SPEC.loader is not None
PROBE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PROBE)


@pytest.mark.parametrize(
    "value",
    ["91.189.82.238", "alchemmist.xyz", "127.0.0.1", "10.250.0.40"],
)
def test_no_public_or_host_fallback(value: str) -> None:
    """The client only accepts the private Service address supplied by the operator."""
    with pytest.raises(
        ValueError,
        match=r"Expected the private Moscow Service ClusterIP"
        r"|does not appear to be an IPv4 or IPv6",
    ):
        PROBE.service_ip(value)


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, PROBE.TITLE, True),
        (302, PROBE.TITLE, False),
        (200, b"default backend", False),
    ],
)
def test_probe_contract(status: int, body: bytes, *, expected: bool) -> None:
    """Preserve the requested hostname for SNI and HTTP while dialing the private IP."""
    host = "www.alchemmist.xyz"
    with (
        patch.object(PROBE.socket, "create_connection") as dial,
        patch.object(PROBE.ssl, "create_default_context") as context,
        patch.object(PROBE.http.client, "HTTPResponse") as response,
    ):
        reply = response.return_value.__enter__.return_value
        reply.status = status
        reply.read.return_value = body
        assert PROBE.probe(host, "10.43.1.2") is expected
        dial.assert_called_once_with(("10.43.1.2", 443), timeout=5)
        wrap = context.return_value.wrap_socket
        wrap.assert_called_once_with(dial.return_value.__enter__.return_value, server_hostname=host)
        assert (
            b"Host: www.alchemmist.xyz\r\n"
            in wrap.return_value.__enter__.return_value.sendall.call_args.args[0]
        )


def test_default_service_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve once and dial only the checked endpoint for both public names."""
    monkeypatch.setattr("sys.argv", [str(PATH)])
    with (
        patch.object(
            PROBE.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("10.43.2.3", 443))]
        ) as dns,
        patch.object(PROBE, "probe", return_value=True) as probe,
    ):
        assert PROBE.main() == 0
        dns.assert_called_once_with(
            "traefik-moscow.traefik-moscow.svc.cluster.local.", 443, type=PROBE.socket.SOCK_STREAM
        )
        assert [c.args for c in probe.call_args_list] == [
            (host, "10.43.2.3") for host in PROBE.HOSTS
        ]


@pytest.mark.parametrize(
    "addresses", [[], ["10.43.2.3", "10.43.2.4"], ["10.43.2.3", "91.189.82.238"], ["::1"]]
)
def test_no_dial_on_invalid_answer(addresses: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not select a convenient subset of an unexpected answer."""
    monkeypatch.setattr("sys.argv", [str(PATH)])
    records = [(2, 1, 6, "", (ip, 443)) for ip in addresses]
    with (
        patch.object(PROBE.socket, "getaddrinfo", return_value=records),
        patch.object(PROBE, "probe") as probe,
    ):
        assert PROBE.main() == 1
        probe.assert_not_called()
