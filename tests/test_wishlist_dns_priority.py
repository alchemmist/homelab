"""Cover every entrance availability combination."""

import itertools

import pytest

from tools.wishlist_dns.select import SITES, select


@pytest.mark.parametrize("bits", itertools.product((False, True), repeat=3))
def test_priority(bits):
    report = "\n".join(
        f"{site} {'up' if up else 'down'}" for site, up in zip(SITES, bits, strict=True)
    )
    if any(bits):
        assert select(report, report) == SITES[bits.index(True)]
    else:
        with pytest.raises(ValueError):
            select(report, report)
