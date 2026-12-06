# Not scheduled: Not yet scheduled: requires individual dependency/side-effect/platform review; not certified by this CI expansion.
"""Offline checks for the Moscow API route repair parser and committed routes."""

import importlib.util
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "repair", ROOT / "ansible/scripts/moscow-api-routes-repair.py"
)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def fixture() -> tuple[str, dict[str, list[str]]]:
    """Build a fixture wg-quick config and the expected per-peer routes."""
    peers: dict[str, list[str]] = {
        key: [addr + "/32"]
        for key, addr in zip(m.PEERS, ["10.250.0.1", "10.250.0.3"], strict=True)
    }
    peers["other"] = ["10.250.0.2/32"]
    text = (
        "[Interface]\nPrivateKey = fixture-not-a-real-key\nAddress = 10.250.0.40/24\n"
    )
    for key, nets in peers.items():
        text += (
            "[Peer]\nPublicKey = "
            + key
            + "\nAllowedIPs = "
            + ",".join(nets)
            + "\nPersistentKeepalive = 25\n"
        )
    return text, peers


def test_only_two_allowedip_lines_change_preserving_private_key_and_other_peers() -> (
    None
):
    """Keep every non-AllowedIPs line and the unrelated peer."""
    text, peers = fixture()
    new, after = m.candidate(text, peers)
    assert m.project(new)[1] == after
    assert after["other"] == peers["other"]
    for key, target in m.PEERS.items():
        assert after[key] == peers[key] + [target]
    assert [l for l in new.splitlines() if not l.startswith("AllowedIPs")] == [
        l for l in text.splitlines() if not l.startswith("AllowedIPs")
    ]


def test_rejects_runtime_drift_and_conflicting_cryptokey_owner() -> None:
    """Refuse drifted runtime peers and an address owned by another peer."""
    text, peers = fixture()
    bad = dict(peers)
    bad["other"] = ["0.0.0.0/0"]
    with pytest.raises(ValueError, match="drift"):
        m.candidate(text, bad)
    text = text.replace("AllowedIPs = 10.250.0.2/32", "AllowedIPs = 0.0.0.0/0")
    with pytest.raises(ValueError, match="another peer"):
        m.candidate(text, bad)


def test_inventory_keeps_exact_api_host_routes_and_no_default() -> None:
    """Keep the committed socrat-4 peer routes and refuse live route mutation."""
    host = yaml.safe_load(
        (ROOT / "ansible/inventory/host_vars/socrat-4.yml").read_text()
    )
    assert host["wg_socrat_extra_allowed_peer_ips"] == {
        "socrat-4": {"socrat-0": ["192.168.0.23/32"], "socrat-1": ["192.168.0.24/32"]}
    }
    source = (ROOT / "ansible/scripts/moscow-api-routes-repair.py").read_text()
    import ast

    literals = {
        n.value
        for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
    }
    calls = [
        n
        for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Name)
        and n.func.id == "run"
    ]
    assert any(
        [getattr(arg, "value", None) for arg in call.args[:3]] == ["ip", "route", "add"]
        for call in calls
    )
    assert "wg-quick" not in source
    assert "systemctl" not in literals
    assert "private-key" not in source


def test_runtime_parser_retains_every_prefix_with_tabs_spaces_or_commas() -> None:
    """Retain every prefix when runtime peers use tabs, spaces, or commas."""
    assert m.allowed_ips("key\t10.0.0.1/32 192.168.0.1/32\n") == {
        "key": ["10.0.0.1/32", "192.168.0.1/32"]
    }
    assert m.allowed_ips("key\t10.0.0.1/32,192.168.0.1/32\n") == {
        "key": ["10.0.0.1/32", "192.168.0.1/32"]
    }
