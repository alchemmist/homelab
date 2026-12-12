"""Offline safety contract for the undelegated, Moscow-only DNS stage."""

import importlib.util
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
PLAY = ROOT / "ansible/playbooks/moscow-authoritative-dns-stage.yml"


def test_retired_stage_cannot_replace_the_live_authority() -> None:
    """The former pre-delegation operation must not replace the commissioned authority."""
    [play] = yaml.safe_load(PLAY.read_text())
    assert play["hosts"] == "socrat-4"
    [task] = play["tasks"]
    assert "public-authoritative-dns.yml" in task["ansible.builtin.fail"]["msg"]


def test_staging_does_not_publish_moscow_web_records() -> None:
    """Publish the VPN address from staging and withhold Moscow web failover names."""
    spec = importlib.util.spec_from_file_location(
        "moscow_stage_zone", ROOT / "ansible/scripts/public_dns_zone.py"
    )
    assert spec is not None
    assert spec.loader is not None
    zone = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(zone)
    for home, vps in [(True, True), (True, False), (False, True), (False, False)]:
        text = zone.render(123, home, vps)
        for name in zone.FAILOVER:
            assert (f"{name} IN A 91.189.82.238" in text.splitlines()) == (name == "monori")
        assert "vpn IN A 91.189.82.238" in text
