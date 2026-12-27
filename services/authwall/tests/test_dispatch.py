"""Exercise the queue boundary without a cluster, credentials or side effects."""

import os
import unittest
from typing import override
from unittest.mock import Mock, patch

from authwall.db import PostgresDB
from authwall.dispatch import Dispatcher
from authwall.server import App
from authwall.store import S3Store

PERSISTENT = 2
TICKET = "a" * 32


class DispatchTests(unittest.TestCase):
    """Check failures on either side of the PostgreSQL ownership transition."""

    @override
    def setUp(self) -> None:
        """Provide independent mocks for the durable ledger and transport."""
        self.db = Mock(spec=PostgresDB)
        self.process = Mock()
        self.dispatch = Dispatcher(self.db, self.process)
        self.client = Mock()
        self.channel = self.client.channel.return_value
        self.channel.basic_get.return_value = (Mock(delivery_tag=7), None, TICKET.encode())
        broker = patch("authwall.dispatch.connect", return_value=self.client)
        broker.start()
        self.addCleanup(broker.stop)

    def test_confirmed_ticket_only(self) -> None:
        """Verify confirmed ticket only."""
        self.channel.basic_get.return_value = (None, None, None)
        self.db.next_ticket.return_value = TICKET
        assert self.dispatch.step()
        self.channel.basic_get.assert_called_once_with("work", auto_ack=False)
        self.channel.confirm_delivery.assert_called_once_with()
        args, kwargs = self.channel.basic_publish.call_args
        assert args[:3] == ("events", "work", TICKET.encode())
        assert args[3].delivery_mode == PERSISTENT
        assert kwargs == {"mandatory": True}
        self.db.claim_ticket.assert_not_called()
        self.process.assert_not_called()

    def test_failed_publish_leaves_outbox(self) -> None:
        """Verify failed publish leaves outbox."""
        self.channel.basic_get.return_value = (None, None, None)
        self.db.next_ticket.return_value = TICKET
        self.channel.basic_publish.side_effect = TimeoutError
        try:
            self.dispatch.step()
        except TimeoutError:
            pass
        else:
            self.fail("Transport failure was swallowed")
        self.db.claim_ticket.assert_not_called()
        self.process.assert_not_called()

    def test_commit_failure_requeues_on_disconnect(self) -> None:
        """Verify commit failure requeues on disconnect."""
        self.db.claim_ticket.side_effect = OSError
        try:
            self.dispatch.step()
        except OSError:
            pass
        else:
            self.fail("Transport failure was swallowed")
        self.channel.basic_ack.assert_not_called()
        self.client.close.assert_called_once_with()
        self.process.assert_not_called()

    def test_ack_loss_then_redelivery_runs_once(self) -> None:
        """Verify ack loss then redelivery runs once."""
        self.db.claim_ticket.side_effect = [True, False]
        self.channel.basic_ack.side_effect = [OSError, None]
        try:
            self.dispatch.step()
        except OSError:
            pass
        else:
            self.fail("Transport failure was swallowed")
        self.process.assert_called_once_with(TICKET)
        assert self.dispatch.step()
        self.process.assert_called_once_with(TICKET)
        self.channel.basic_ack.assert_called_with(7)

    def test_malformed_ticket_is_dead_lettered(self) -> None:
        """Verify malformed ticket is dead lettered."""
        self.channel.basic_get.return_value = (Mock(delivery_tag=7), None, b"not-a-ticket")
        assert self.dispatch.step()
        self.channel.basic_reject.assert_called_once_with(7, requeue=False)
        self.db.claim_ticket.assert_not_called()
        self.process.assert_not_called()

    def test_accept_only_queues_and_wakes(self) -> None:
        """Verify accept only queues and wakes."""
        store = Mock(spec=S3Store)
        with (
            patch.dict(
                os.environ,
                {
                    "AUTHWALL_RABBITMQ": "true",
                    "N8N_WEBHOOK_URL": "https://example.invalid",
                    "WALLPAPER_JOB_TOKEN": "fixture",
                },
            ),
            patch("authwall.server.open_db", return_value=self.db),
            patch("authwall.server.open_store", return_value=store),
            patch("authwall.server.threading.Thread") as thread,
        ):
            app = App()
            ticket = app.accept_upload("private", b"image")
        self.db.enqueue.assert_called_once_with(ticket, "private")
        store.put.assert_called_once_with("sources/" + ticket, b"image", "application/octet-stream")
        store.job_urls.assert_not_called()
        thread.assert_not_called()
        assert app.dispatcher is not None
        assert app.dispatcher.wake.is_set()

    def test_missing_remote_configuration_cannot_fall_back(self) -> None:
        """Verify missing remote configuration cannot fall back."""
        with (
            patch.dict(os.environ, {"AUTHWALL_RABBITMQ": "true"}, clear=True),
            patch("authwall.server.open_db", return_value=self.db),
            patch("authwall.server.open_store", return_value=Mock(spec=S3Store)),
        ):
            try:
                App()
            except ValueError:
                return
            self.fail("Enabled dispatcher accepted missing credentials")
