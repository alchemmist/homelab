"""Verify Rancher gateway socket selection without contacting the management plane."""

import runpy
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "ansible/files/verify_rancher_nodes.py"


@pytest.mark.parametrize("gateway", ["10.250.0.1", "10.250.0.3"])
def test_gateway_verifies_hostname_over_pinned_mesh_socket(gateway: str) -> None:
    """Each gateway uses the same source interface, TLS identity and verification defaults."""
    module = runpy.run_path(str(SCRIPT))
    host = "rancher.socrat.alchemmist.xyz"
    with (
        patch("socket.create_connection") as dial,
        patch("ssl.create_default_context") as tls,
        patch("http.client.HTTPSConnection", return_value=MagicMock()) as client,
    ):
        actual = module["gateway_connection"](gateway)
    tls.assert_called_once_with()
    client.assert_called_once_with(host, timeout=30, context=tls.return_value)
    dial.assert_called_once_with((gateway, 443), 30, source_address=("10.250.0.1", 0))
    tls.return_value.wrap_socket.assert_called_once_with(
        dial.return_value.__enter__.return_value, server_hostname=host
    )
    assert actual.sock is tls.return_value.wrap_socket.return_value
