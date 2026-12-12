"""Contracts for the private API DNS shadow renderer."""

from tools.private_api_dns.shadow import NAME, SITES, render, select


def report(*healthy: str, at: int = 100) -> dict[str, object]:
    """Build one witness observation over the full site set."""
    return {"at": at, "ready": {site: site in healthy for site in SITES}}


def test_order_and_loss_of_moscow_witness() -> None:
    """The freshest complete quorum wins whatever order the witnesses arrive in."""
    for healthy in [tuple(SITES), ("moscow", "nl"), ("nl",), ("moscow", "nl"), tuple(SITES)]:
        votes = {peer: report(*healthy) for peer in ("home", "nl")}
        assert select(votes, 100) == healthy[0]


def test_reject_stale_future_partial_and_untrusted_votes() -> None:
    """Stale, future, partial and bool-valued observations never vote."""
    for other in [
        report("home", at=39),
        report("home", at=101),
        {"at": 100, "ready": {"home": True}},
        {"at": 100, "ready": dict.fromkeys(SITES, 1)},
    ]:
        assert (
            select({"home": report("home"), "moscow": other, "extra": report("home")}, 100) is None
        )
    assert select({"home": report("home"), "nl": report("nl")}, 100) is None


def test_record_is_private_and_scoped() -> None:
    """The record stays a scoped local= plus one host-record with the pilot TTL."""
    for site, ip in SITES.items():
        assert render(site).splitlines() == [f"local=/{NAME}/", f"host-record={NAME},{ip},15"]


def test_lease_expires_without_extending_replayed_evidence() -> None:
    """A granted lease expires on its own clock; replays never extend it."""
    from tools.private_api_dns.lease import admit

    reports = {"home": report("moscow", at=99), "nl": report("moscow", at=107)}
    answers = (SITES["moscow"],)
    grant = admit(reports, 7, 7, answers, now=109, monotonic=20)
    assert grant is not None
    assert grant.serves(7, answers, 69)
    assert not grant.serves(7, answers, 70)
    assert admit(reports, 7, 7, answers, now=119, monotonic=30) == grant
    assert not grant.serves(8, answers, 21)
    assert not grant.serves(7, (SITES["home"],), 21)
    assert admit(reports, 8, 7, answers, now=120, monotonic=31) is None
    assert admit(reports, 7, 7, answers, now=159, monotonic=70) is None
    assert admit({"home": reports["home"]}, 7, 7, answers, now=120, monotonic=31) is None


def test_exact_home_expiry_does_not_mask_live_moscow_quorum() -> None:
    """Home expiring exactly at the edge must not mask the still-live Moscow quorum."""
    from tools.private_api_dns.lease import admit

    home_deadline = 8.25
    moscow_deadline = 63.25

    votes = {
        "home": report("home", "moscow", at=40),
        "moscow": report("home", "moscow", at=95),
        "nl": report("moscow", at=98),
    }
    assert select(votes, 99.75) == "home"
    almost = admit(votes, 4, 4, (SITES["home"],), now=99.75, monotonic=8)
    assert almost is not None
    assert almost.deadline == home_deadline
    assert not almost.serves(4, (SITES["home"],), home_deadline)
    assert select(votes, 100) == "moscow"
    assert admit(votes, 4, 4, (SITES["home"],), now=100, monotonic=home_deadline) is None
    grant = admit(votes, 5, 5, (SITES["moscow"],), now=100, monotonic=home_deadline)
    assert grant is not None
    assert grant.deadline == moscow_deadline
    assert select(votes, 155) is None
