from tools.private_api_dns.shadow import NAME, SITES, render, select


def report(*healthy, at=100):
    return {"at": at, "ready": {site: site in healthy for site in SITES}}


def test_order_and_loss_of_moscow_witness():
    for healthy in [tuple(SITES), ("moscow", "nl"), ("nl",), ("moscow", "nl"), tuple(SITES)]:
        votes = {peer: report(*healthy) for peer in ("home", "nl")}
        assert select(votes, 100) == healthy[0]


def test_reject_stale_future_partial_and_untrusted_votes():
    for other in [report("home", at=39), report("home", at=101),
                  {"at": 100, "ready": {"home": True}}, {"at": 100, "ready": dict.fromkeys(SITES, 1)}]:
        assert select({"home": report("home"), "moscow": other, "extra": report("home")}, 100) is None
    assert select({"home": report("home"), "nl": report("nl")}, 100) is None


def test_record_is_private_and_scoped():
    for site, ip in SITES.items():
        assert render(site).splitlines() == [f"local=/{NAME}/", f"host-record={NAME},{ip},15"]
