"""Check independent failover, quorum loss and scope of priority decisions."""

from tools.public_web_dns.priority import decisions


def test_site_loss_and_partial_application_failure() -> None:
    report = {
        "wishlist": {"moscow": True, "nl": True},
        "wiki": {"nl": True},
        "vpn": {"nl": True},
    }
    assert decisions(["wishlist", "wiki"], {"external": report, "moscow": report}) == {
        "wishlist": "moscow",
        "wiki": "nl",
    }
    assert decisions(["wiki"], {"external": report}) == {"wiki": None}
