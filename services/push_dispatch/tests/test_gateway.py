"""Exercise immutable stage identity and AMQP settlement without external services."""

import json
import unittest
import uuid
from typing import override
from unittest.mock import Mock, patch

from services.push_dispatch import gateway
from services.push_dispatch.ledger import BLOG, WIKI, Ledger, project


class HandoffTests(unittest.TestCase):
    """Keep every side effect synthetic."""

    @override
    def setUp(self) -> None:
        """Create a fresh delivery, worker and stubbed tenant for each case."""
        self.key = str(uuid.uuid4())
        self.db = Mock(spec=Ledger, tenant=BLOG)
        self.app = gateway.Gateway(self.db, "fixture")
        self.client = Mock()
        self.channel = self.client.channel.return_value
        self.channel.basic_get.return_value = (Mock(delivery_tag=1), None, self.key.encode())
        conn = patch.object(gateway, "connect", return_value=self.client)
        call = patch.object(gateway, "execute", return_value="[]")
        conn.start()
        self.execute = call.start()
        self.addCleanup(conn.stop)
        self.addCleanup(call.stop)

    def test_project_push(self) -> None:
        """Drop webhook decorations, keep the revision and filter irrelevant refs."""
        for tenant, stage, repo in (
            (BLOG, "validate", "alchemmist/blog"),
            (WIKI, "check", "alchemmist/socrat-bot"),
        ):
            event = {
                "before": "a" * 40,
                "after": "b" * 40,
                "ref": "refs/heads/main",
                "repository": {"full_name": repo},
            }
            result = project(tenant, stage, {**event, "private": "omit"})
            assert result is not None
            assert result[0] == "b" * 40
            assert json.loads(result[1]) == event
            assert project(tenant, stage, {**event, "ref": "other"}) is None

    def test_publish(self) -> None:
        """Send persistent opaque tickets and require routing and confirmation."""
        self.channel.basic_get.return_value = (None, None, None)
        self.db.pending.return_value = self.key
        assert self.app.step()
        self.channel.confirm_delivery.assert_called_once_with()
        args, kwargs = self.channel.basic_publish.call_args
        assert args[:3] == ("events", "work", self.key.encode())
        assert kwargs == {"mandatory": True}
        self.execute.assert_not_called()

    def test_ack_loss(self) -> None:
        """Never re-run an owned worker stage on redelivery."""
        self.db.claim.side_effect = [("validate", "{}"), None]
        self.channel.basic_ack.side_effect = [OSError, None]
        try:
            self.app.step()
        except OSError:
            pass
        else:
            self.fail("ACK failure not reported")
        assert self.app.step()
        self.execute.assert_called_once_with(BLOG, "fixture", "validate", "{}")
        self.db.finish.assert_called_once_with(self.key, "[]")

    def test_uncertain_write(self) -> None:
        """Preserve a hold when the worker reply is lost."""
        self.db.claim.return_value = ("create-pr", "{}")
        self.execute.side_effect = TimeoutError
        try:
            self.app.step()
        except TimeoutError:
            pass
        else:
            self.fail("Worker timeout not reported")
        self.db.finish.assert_called_once_with(self.key, None)

    def test_malformed_ticket(self) -> None:
        """Reject malformed messages before consulting the ledger."""
        self.channel.basic_get.return_value = (Mock(delivery_tag=1), None, b"bad")
        assert self.app.step()
        self.channel.basic_reject.assert_called_once_with(1, requeue=False)
        self.db.claim.assert_not_called()
        self.execute.assert_not_called()
