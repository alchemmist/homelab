"""Renewal inventory: same owner, new revision, new wire identity."""

import pytest

from ci.quality.entrance_revision_inventory import advanced


def test_renewal_requires_same_owner_new_revision_and_new_wire_identity() -> None:
    """Require the same owner with both a new revision and a new leaf identity."""
    before = {"h": {"uid": "a", "revision": 1, "leaf": "old"}}
    good = {"uid": "a", "revision": 2, "leaf": "new"}
    assert advanced(before, {"h": good})
    for change in ({"uid": "b"}, {"revision": 1}, {"leaf": "old"}):
        assert not advanced(before, {"h": {**good, **change}})
    with pytest.raises(ValueError, match="Changed cohort"):
        advanced(before, {})
