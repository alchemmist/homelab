"""Tests for the wireguard_tcp_transport role files."""

import importlib.util
import unittest
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3] / "ansible/roles/wireguard_tcp_transport/files"


def load(name: str) -> ModuleType:
    """Load one role file module by name for direct assertions."""
    spec = importlib.util.spec_from_file_location(name, ROOT / (name + ".py"))
    if spec is None or spec.loader is None:
        failure = "transport role module missing for test"
        raise SystemExit(failure)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ENDPOINT = load("endpoint")
HEALTH = load("health")
CONFIG = (
    "[Interface]\n"
    "PrivateKey = secret\n\n"
    "[Peer]\n"
    "PublicKey = first\n"
    "AllowedIPs = 10.0.0.1/32, 192.168.0.24/32\n"
    "Endpoint = old:123\n"
    "PersistentKeepalive = 25\n\n"
    "[Peer]\n"
    "PublicKey = other\n"
    "Endpoint = other:123\n"
)


class TransportTests(unittest.TestCase):
    """Tests or helper for TransportTests."""

    def test_preserves_secrets_other_peer_and_routes(self) -> None:
        expected = CONFIG.replace("Endpoint = old:123", "Endpoint = 127.0.0.1:51840")
        assert ENDPOINT.update_config(CONFIG, "first", "127.0.0.1:51840") == expected
        assert ENDPOINT.update_config(expected, "first", "127.0.0.1:51840") == expected

    def test_server_removes_only_client_endpoint(self) -> None:
        assert ENDPOINT.update_config(CONFIG, "first", "") == CONFIG.replace(
            "Endpoint = old:123\n", ""
        )

    def test_missing_and_duplicate_peers_fail_closed(self) -> None:
        for original, key in [
            (CONFIG, "missing"),
            (CONFIG + "\n[Peer]\nPublicKey = first\n", "first"),
        ]:
            with pytest.raises(ValueError, match=r"^Expected exactly one matching peer$"):
                ENDPOINT.update_config(original, key, "")

    def test_saveconfig_fails_closed(self) -> None:
        with pytest.raises(ValueError, match=r"^SaveConfig must be disabled$"):
            ENDPOINT.update_config(
                CONFIG.replace("[Interface]", "[Interface]\nSaveConfig = true"),
                "first",
                "",
            )

    def test_three_failures_restart_and_cooldown(self) -> None:
        state: dict[str, float] = {}
        for now in (60, 75):
            state, restart = HEALTH.next_state(state, now=now, healthy=False)
            assert not restart
        state, restart = HEALTH.next_state(state, now=90, healthy=False)
        assert restart
        for now in (105, 120, 135):
            state, restart = HEALTH.next_state(state, now=now, healthy=False)
            assert not restart
        state, restart = HEALTH.next_state(state, now=150, healthy=False)
        assert restart

    def test_success_and_boot_grace(self) -> None:
        state, restart = HEALTH.next_state({"failures": 10}, now=59, healthy=False)
        assert not restart
        state, restart = HEALTH.next_state(state, now=70, healthy=True)
        assert state["failures"] == 0
        assert not restart


if __name__ == "__main__":
    unittest.main()
