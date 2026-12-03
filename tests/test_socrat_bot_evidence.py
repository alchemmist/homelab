"""Offline evidence boundaries: successful routes do not prove Telegram delivery."""

import unittest

from ci.quality.socrat_bot_delivery import evidence


class EvidenceTests(unittest.TestCase):
    def test_route_success_never_proves_registration_or_delivery(self):
        for result in ("matched", "transport-unverified", "unexpected-response"):
            with self.subTest(result=result):
                routes = dict.fromkeys(("home", "nl", "moscow"), result)
                report = evidence(routes, "nl")
                self.assertEqual(report["configuredWebhookIPSite"], "nl")
                self.assertEqual(report["anonymousRoutes"], routes)
                self.assertIs(report["telegramRegistrationVerified"], False)
                self.assertIs(report["eventDeliveryVerified"], False)
                routes.clear()
                self.assertEqual(len(report["anonymousRoutes"]), 3)
