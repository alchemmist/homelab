"""Verify live selection order including loss and recovery."""

import pytest

from tools.public_web_dns import round as probe


@pytest.mark.parametrize(
    ("healthy", "expected"),
    [
        ({"nl", "moscow", "home"}, "home"),
        ({"nl", "moscow"}, "moscow"),
        ({"nl"}, "nl"),
        (set(), None),
    ],
)
def test_select(monkeypatch, healthy, expected):
    monkeypatch.setattr(
        probe,
        "check",
        lambda host, ip: (
            "matched" if ip in {probe.SITES[s] for s in healthy} else "timeout"
        ),
    )
    assert probe.choose("wishlist") == ("wishlist", expected)
