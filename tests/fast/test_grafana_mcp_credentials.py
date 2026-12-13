"""Tests for the Grafana MCP credential bootstrap."""

import base64
import importlib.util
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

MODULE_PATH = (
    Path(__file__).resolve().parents[2] / "ansible/roles/grafana_mcp/files/bootstrap_credentials.py"
)
SPEC = importlib.util.spec_from_file_location("bootstrap_credentials", MODULE_PATH)
assert SPEC is not None
assert SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
with patch.object(sys, "path", [str(Path(__file__).resolve().parents[2] / "scripts"), *sys.path]):
    SPEC.loader.exec_module(MODULE)

CLIENT_TOKEN_MIN_LENGTH = 64


def secret(**values: str) -> dict[str, dict[str, str]]:
    """Build a Kubernetes secret shape with base64-encoded data fields."""
    return {
        "data": {key: base64.b64encode(value.encode()).decode() for key, value in values.items()}
    }


class CredentialsTests(unittest.TestCase):
    """Validate Grafana MCP service-account credential handling."""

    def test_existing_valid_secret_is_preserved(self) -> None:
        """Keep a valid committed secret without persisting anything."""
        grafana = Mock()
        grafana.request.side_effect = [
            {"serviceAccounts": [{"id": 12, "name": "socrat-mcp", "role": "Viewer"}]},
            {"id": 1},
        ]
        persist = Mock()
        result = MODULE.bootstrap(
            grafana,
            secret(
                **{
                    "grafana-token": "existing",
                    "client-token": "client",
                    "service-account-id": "12",
                }
            ),
            persist,
        )
        assert result == {"changed": False}
        persist.assert_not_called()
        assert grafana.request.call_args.kwargs["token"] == "existing"

    def test_existing_secret_does_not_require_admin(self) -> None:
        """Verify an existing secret with a plain, non-admin token probe."""
        grafana = Mock()
        persist = Mock()
        result = MODULE.bootstrap(
            grafana,
            secret(
                **{
                    "grafana-token": "existing",
                    "client-token": "client",
                    "service-account-id": "12",
                }
            ),
            persist,
            has_admin=False,
        )
        assert not result["changed"]
        grafana.request.assert_called_once_with("GET", "/api/org", token="existing")
        persist.assert_not_called()

    def test_creation_uses_viewer_and_distinct_credentials(self) -> None:
        """Create a Viewer account with independent client and server tokens."""
        grafana = Mock()
        grafana.request.side_effect = [
            {"serviceAccounts": []},
            {"id": 12},
            {"id": 7, "key": "grafana-secret"},
            {"id": 1},
        ]
        persist = Mock()
        assert MODULE.bootstrap(grafana, None, persist)["changed"]
        assert grafana.request.call_args_list[1].args[2]["role"] == "Viewer"
        data = persist.call_args.args[0]["stringData"]
        assert data["grafana-token"] == "grafana-secret"
        assert data["client-token"] != data["grafana-token"]
        assert len(data["client-token"]) >= CLIENT_TOKEN_MIN_LENGTH

    def test_failed_persistence_revokes_only_new_token(self) -> None:
        """Revoke the freshly created token when persistence fails."""
        grafana = Mock()
        grafana.request.side_effect = [
            {"serviceAccounts": [{"id": 12, "name": "socrat-mcp", "role": "Viewer"}]},
            {"id": 7, "key": "secret"},
            {},
            {},
        ]
        with pytest.raises(MODULE.BootstrapError, match="newly created token revoked"):
            MODULE.bootstrap(grafana, None, Mock(side_effect=RuntimeError("secret")))
        grafana.request.assert_called_with("DELETE", "/api/serviceaccounts/12/tokens/7")

    def test_token_replacement_preserves_client_token(self) -> None:
        """Rotate only the server token and keep the client token stable."""
        grafana = Mock()
        grafana.request.side_effect = [
            {"serviceAccounts": [{"id": 12, "name": "socrat-mcp", "role": "Viewer"}]},
            MODULE.BootstrapError("expired"),
            {"id": 8, "key": "replacement"},
            {},
        ]
        persist = Mock()
        MODULE.bootstrap(
            grafana,
            secret(
                **{
                    "grafana-token": "old",
                    "client-token": "stable",
                    "service-account-id": "12",
                }
            ),
            persist,
        )
        assert persist.call_args.args[0]["stringData"]["client-token"] == "stable"

    def test_disabled_account_is_not_reenabled(self) -> None:
        """Refuse to re-enable a disabled service account."""
        grafana = Mock()
        grafana.request.return_value = {
            "serviceAccounts": [
                {"id": 12, "name": "socrat-mcp", "role": "Viewer", "isDisabled": True}
            ]
        }
        persist = Mock()
        with pytest.raises(MODULE.BootstrapError, match="disabled"):
            MODULE.bootstrap(grafana, None, persist)
        persist.assert_not_called()


@pytest.mark.parametrize(
    ("name", "answer"),
    [
        ("wrong", "10.43.1.23"),
        ("http-web", ""),
        ("http-web", "10.43.1.24"),
        ("http-web", "10.43.1.23\n192.0.2.1"),
    ],
)
def test_bad_route_stops_before_credentials(
    name: str, answer: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The staged helper never reads stdin or a Secret after a DNS or port mismatch."""
    service = {
        "type": "ClusterIP",
        "clusterIP": "10.43.1.23",
        "ports": [{"name": name, "port": 80, "protocol": "TCP"}],
    }
    read = Mock(side_effect=[json.dumps({"spec": service}), answer])
    monkeypatch.setattr(MODULE.subprocess, "check_output", read)
    secret = Mock(side_effect=AssertionError("unexpected Secret access"))
    monkeypatch.setattr(MODULE, "kubectl", secret)
    monkeypatch.setattr(
        MODULE.json, "load", Mock(side_effect=AssertionError("unexpected stdin read"))
    )
    monkeypatch.setenv("K3S_CONFIG_FILE", "fixture")
    assert MODULE.main() == 1
    secret.assert_not_called()
    assert read.call_args_list[0].args[0][:4] == MODULE.KUBECTL


if __name__ == "__main__":
    unittest.main()
