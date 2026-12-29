"""The three chart-local VPN preparer copies must stay byte-identical.

Each chart packages `service-vpn/prepare.py` through `.Files.Get`, so the
charts stay standalone, but there is a single reviewed source: editing one
copy without the others silently diverges the rendered ConfigMaps. This
parity check makes a one-sided edit fail offline.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

PREPARER = (
    "charts/img-proxy/service-vpn/prepare.py",
    "charts/remark42/service-vpn/prepare.py",
    "charts/socrat-bot/service-vpn/prepare.py",
)


def test_service_vpn_preparers_are_byte_identical() -> None:
    """All three packaged preparers carry the same bytes."""
    contents = {ROOT / path: (ROOT / path).read_bytes() for path in PREPARER}
    assert len(set(contents.values())) == 1, contents.keys()


def test_each_chart_packages_its_own_preparer() -> None:
    """Every consumer still embeds the chart-local copy, never a sibling chart."""
    templates = {
        "charts/img-proxy": "charts/img-proxy/templates/service-vpn.yaml",
        "charts/remark42": "charts/remark42/templates/service-vpn.yaml",
        "charts/socrat-bot": "charts/socrat-bot/templates/telegram-relay.yaml",
    }
    for chart, template in templates.items():
        assert 'service-vpn/prepare.py' in (ROOT / template).read_text(), chart
