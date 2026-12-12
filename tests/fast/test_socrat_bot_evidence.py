"""Offline evidence boundaries: successful routes do not prove Telegram delivery."""

import pytest

from ci.quality.socrat_bot_delivery import evidence


@pytest.mark.parametrize("result", ["matched", "transport-unverified", "unexpected-response"])
def test_route_success_never_proves_registration_or_delivery(result: str) -> None:
    """A route hit never upgrades into a registration or delivery claim."""
    routes = dict.fromkeys(("home", "nl", "moscow"), result)
    report = evidence(routes, "nl")
    assert report["configuredWebhookIPSite"] == "nl"
    assert report["anonymousRoutes"] == routes
    assert report["telegramRegistrationVerified"] is False
    assert report["eventDeliveryVerified"] is False
    routes.clear()
    recorded = dict[str, str](report["anonymousRoutes"])
    anonymous_sites = 3
    assert len(recorded) == anonymous_sites
