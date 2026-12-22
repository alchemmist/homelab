"""Verify the public zone renderer used by the authoritative DNS refresh."""

import ipaddress
import runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PUBLISHER = runpy.run_path(str(ROOT / "ansible/scripts/kosm-public-zones.py"))


def test_kosm_domains_use_shared_nameservers(tmp_path: Path) -> None:
    """An address change updates the zone without changing its nameservers."""
    publish = PUBLISHER["publish_zones"]
    path = tmp_path / "db.example.ru"

    publish(tmp_path, ["example.ru"], ipaddress.IPv4Address("192.0.2.1"))
    first = path.read_text()
    assert "$ORIGIN example.ru." in first
    for number in (1, 2, 3):
        assert f"@ IN NS ns{number}.alchemmist.xyz." in first

    publish(tmp_path, ["example.ru"], ipaddress.IPv4Address("192.0.2.2"))
    second = path.read_text()
    assert "@ IN A 192.0.2.2" in second
    assert int(second.splitlines()[2].split()[5]) > int(
        first.splitlines()[2].split()[5]
    )

    publish(tmp_path, [], ipaddress.IPv4Address("192.0.2.2"))
    assert not path.exists()


def test_kosm_domain_feed_validation() -> None:
    """The feed cannot write the platform zone or inject zone directives."""
    valid = PUBLISHER["valid_domain"]
    assert valid("example.ru")
    assert not valid("alchemmist.xyz")
    assert not valid("kosm.socrat.alchemmist.xyz")
    assert not valid("../other.example")
    assert not valid("example.ru\n@ IN A 127.0.0.1")
