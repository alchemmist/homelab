"""Exercise the durable n8n claim boundary without network traffic."""

import importlib
import pathlib
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from typing import override
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "backend"))
import pytest
from core import Failure, Store
from dispatcher import Dispatcher
from test_triage import event

CURRENT_TAG = 3


class AlertTransportTests(unittest.TestCase):
    """Use a real isolated store and fake only the wire driver."""

    @override
    def setUp(self) -> None:
        """Allocate one job and a fresh channel for each handoff."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(directory.name + "/db", rabbit_dispatch=True)
        self.key = self.store.enqueue(event())["job_id"]
        self.driver = MagicMock()
        modules = patch.dict(sys.modules, pika=self.driver)
        modules.start()
        self.addCleanup(modules.stop)
        self.transport = importlib.import_module("alert_transport")
        self.channel = MagicMock()
        client = patch.object(self.transport, "connection")
        self.connection = client.start().return_value
        self.connection.__enter__.return_value.channel.return_value = self.channel
        self.addCleanup(client.stop)
        self.post = MagicMock()
        self.dispatcher = Dispatcher(self.store, "unused", enabled=True, post=self.post)
        self.dispatcher.publish = self.transport.publish

    def send(self) -> bytes:
        """Publish the single runnable ticket without granting ownership."""
        self.dispatcher.tick()
        self.channel.confirm_delivery.assert_called_once_with()
        args, kwargs = self.channel.basic_publish.call_args
        assert args[:2] == ("events", "work")
        assert kwargs == {"mandatory": True}
        self.driver.BasicProperties.assert_called_once_with(delivery_mode=2)
        self.post.assert_called_once_with()
        assert self.store.get(str(self.key))["state"] == "queued"
        body: bytes = args[2]
        assert body.endswith(b":" + str(self.key).encode())
        return body

    def claim(self, execution: str = "100") -> dict[str, object]:
        """Perform one v1 claim, using a distinct clock on every request."""
        return self.store.owners.claim(execution, "durable-v1", time.time())

    def test_confirm_required(self) -> None:
        """Never wake through a failed publish or bypass via legacy claim."""
        self.channel.basic_publish.side_effect = TimeoutError
        with pytest.raises(TimeoutError):
            self.dispatcher.tick()
        self.post.assert_not_called()
        with pytest.raises(Failure, match="DURABLE_CLAIM_REQUIRED"):
            self.store.claim()
        assert self.store.reserve_dispatch()[0] is None
        self.channel.basic_get.return_value = (None, None, None)
        with pytest.raises(OSError, match="ALERT_TICKET_UNAVAILABLE"):
            self.claim()
        assert self.store.get(str(self.key))["attempts"] == 0

    def test_stale_and_poison_then_commit_before_ack(self) -> None:
        """Quarantine poison, discard stale generations and replay without another get."""
        ticket = self.send()
        self.channel.basic_get.side_effect = [
            (SimpleNamespace(delivery_tag=1), None, b"invalid"),
            (SimpleNamespace(delivery_tag=2), None, b"0" * 32 + ticket[32:]),
            (SimpleNamespace(delivery_tag=3), None, ticket),
        ]

        def ack(tag: int) -> None:
            """Observe the committed owner from an independent connection."""
            if tag == CURRENT_TAG:
                with self.store.read_db() as db:
                    assert (
                        db.execute(
                            "SELECT execution_id FROM workflow_wait_owner WHERE job_id=?",
                            (self.key,),
                        ).fetchone()[0]
                        == "100"
                    )

        self.channel.basic_ack.side_effect = ack
        receipt = self.claim()
        assert receipt["job_id"] == self.key
        self.channel.basic_reject.assert_called_once_with(1, requeue=False)
        assert [c.args for c in self.channel.basic_ack.call_args_list] == [(2,), (3,)]
        assert self.claim() == receipt
        assert self.store.get(str(self.key))["attempts"] == 1

    def test_ack_loss_replays_committed_claim(self) -> None:
        """A lost broker ACK must never allocate a second execution."""
        ticket = self.send()
        self.channel.basic_get.return_value = SimpleNamespace(delivery_tag=1), None, ticket
        self.channel.basic_ack.side_effect = TimeoutError
        original = self.claim()
        assert original["job_id"] == self.key
        assert self.claim() == original
        self.channel.basic_get.assert_called_once_with("work", auto_ack=False)
        assert self.store.get(str(self.key))["attempts"] == 1

    def test_revoked_job_cannot_claim_another(self) -> None:
        """A stale ticket never becomes permission to process an unrelated alert."""
        ticket = self.send()
        self.channel.basic_get.return_value = SimpleNamespace(delivery_tag=1), None, ticket
        with self.store.db() as db:
            db.execute("UPDATE jobs SET state='dead' WHERE id=?", (self.key,))
        other = self.store.enqueue(event("resolved"))["job_id"]
        assert self.claim()["job_id"] == ""
        assert self.store.get(str(other))["attempts"] == 0
        self.channel.basic_ack.assert_called_once_with(1)

    def test_confirm_timeout_retry_after_restart(self) -> None:
        """A replacement generation supersedes an ambiguous publish."""
        self.channel.basic_publish.side_effect = TimeoutError
        with pytest.raises(TimeoutError):
            self.dispatcher.tick()
        original = self.channel.basic_publish.call_args.args[2]
        self.store = Store(self.store.path, rabbit_dispatch=True)
        with self.store.db() as db:
            db.execute("UPDATE dispatch SET deadline=0")
        replacement, _ = self.store.reserve_dispatch()
        assert replacement is not None
        assert replacement.encode() != original
        self.channel.basic_get.side_effect = [
            (SimpleNamespace(delivery_tag=1), None, original),
            (SimpleNamespace(delivery_tag=2), None, replacement.encode()),
        ]
        assert self.claim()["job_id"] == self.key
        assert [c.args for c in self.channel.basic_ack.call_args_list] == [(1,), (2,)]

    def test_confirmed_without_wake_database_rollback(self) -> None:
        """Leave the orphan on Common; a legacy reservation fences it without a replay."""
        ticket, deadline = self.store.reserve_dispatch()
        assert ticket
        assert deadline
        self.transport.publish(ticket)
        self.post.assert_not_called()
        self.store = Store(self.store.path, rabbit_dispatch=False)
        assert self.store.reserve_dispatch(deadline - 1) == (None, deadline)
        replacement, _ = self.store.reserve_dispatch(deadline + 1)
        assert replacement
        assert ":" not in replacement
        assert not self.store.dispatch_current(ticket)
        receipt = self.claim()
        assert receipt["job_id"] == self.key
        assert self.claim() == receipt
        self.channel.basic_get.assert_not_called()
        self.channel.basic_ack.assert_not_called()

    def test_orphan_cleanup_after_interrupted_legacy_reservation(self) -> None:
        """Only a new Common generation may clean up the orphan before publishing."""
        ticket, deadline = self.store.reserve_dispatch()
        assert ticket
        assert deadline
        self.transport.publish(ticket)
        legacy = Store(self.store.path, rabbit_dispatch=False)
        nonce, retry = legacy.reserve_dispatch(deadline + 1)
        assert nonce
        assert retry
        self.store = Store(self.store.path, rabbit_dispatch=True)
        fresh, _ = self.store.reserve_dispatch(retry + 1)
        assert fresh
        assert fresh != ticket
        self.channel.reset_mock()
        self.channel.basic_get.side_effect = [
            (SimpleNamespace(delivery_tag=1), None, ticket.encode()),
            (None, None, None),
        ]
        self.transport.dispatch(fresh, self.store.dispatch_current)
        self.channel.basic_ack.assert_called_once_with(1)
        calls = [c[0] for c in self.channel.method_calls]
        assert calls.index("basic_ack") < calls.index("basic_publish")
        assert self.channel.basic_publish.call_args.args[2] == fresh.encode()
        assert self.store.dispatch_current(fresh)
        assert self.store.get(str(self.key))["attempts"] == 0

    def test_commit_failure_leaves_ticket_unacked(self) -> None:
        """A failed ownership transaction cannot consume the ticket."""
        ticket = self.send()
        self.channel.basic_get.return_value = SimpleNamespace(delivery_tag=1), None, ticket
        with (
            patch.object(self.store.owners, "_claim_fresh", side_effect=OSError),
            pytest.raises(OSError, match="ALERT_TRANSPORT_UNAVAILABLE"),
        ):
            self.claim()
        self.channel.basic_ack.assert_not_called()
        assert self.store.get(str(self.key))["attempts"] == 0
        assert self.claim()["job_id"] == self.key

    def test_projected_credentials(self) -> None:
        """Preserve spaces, tolerate one terminal newline, reject empty or multiline files."""
        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(self.transport, "ROOT", pathlib.Path(root)),
        ):
            path = pathlib.Path(root) / "credential"
            for ending in ("", "\n", "\r\n"):
                path.write_bytes(b" value " + ending.encode())
                assert self.transport.projected_credential(path.name) == " value "
            for invalid in (b"", b"\n", b"a\nb", b"a\n\n"):
                path.write_bytes(invalid)
                with pytest.raises(ValueError, match="INVALID_RABBITMQ_CREDENTIAL_FILE"):
                    self.transport.projected_credential(path.name)

    def test_bare_nonce_never_clears_the_current_reservation(self) -> None:
        """Reject a legacy UUID and leave a current ticket usable."""
        current = self.send()
        self.channel.basic_get.side_effect = [
            (SimpleNamespace(delivery_tag=1), None, current.partition(b":")[0]),
            (None, None, None),
            (SimpleNamespace(delivery_tag=2), None, current),
        ]
        with pytest.raises(OSError, match="ALERT_TICKET_UNAVAILABLE"):
            self.claim()
        self.channel.basic_reject.assert_called_once_with(1, requeue=False)
        assert self.store.dispatch_status()["attempts"] == 1
        assert self.claim()["job_id"] == self.key

    def test_bounded_drain_leaves_next_delivery_for_next_pull(self) -> None:
        """Every stale delivery makes progress even across a full drain window."""
        ticket = self.send()
        limit = self.transport.MAX_DRAIN
        stale = b"0" * 32 + ticket[32:]
        self.channel.basic_get.side_effect = [
            (SimpleNamespace(delivery_tag=n), None, stale) for n in range(1, limit + 1)
        ] + [(SimpleNamespace(delivery_tag=limit + 1), None, ticket)]
        with pytest.raises(OSError, match="ALERT_TICKET_UNAVAILABLE"):
            self.claim()
        assert self.channel.basic_get.call_count == self.channel.basic_ack.call_count == limit
        assert self.claim()["job_id"] == self.key

    def test_no_spin_after_release(self) -> None:
        """Do not fetch a delivery we just requeued."""
        self.channel.basic_get.return_value = SimpleNamespace(delivery_tag=1), None, self.send()
        assert self.transport.consume(lambda _: (None, False)) is None
        self.channel.basic_reject.assert_called_once_with(1, requeue=True)
        self.channel.basic_get.assert_called_once_with("work", auto_ack=False)

    def test_close_failure_after_commit_preserves_receipt(self) -> None:
        """Return the durable owner even when graceful teardown fails."""
        self.channel.basic_get.return_value = SimpleNamespace(delivery_tag=1), None, self.send()
        self.connection.__exit__.side_effect = TimeoutError
        receipt = self.claim()
        assert receipt["job_id"] == self.key
        assert self.claim() == receipt
        self.channel.basic_ack.assert_called_once_with(1)

    def test_capacity_recovery_precedes_publish(self) -> None:
        """Clear a full window of stale work before asking for any capacity."""
        ticket, _ = self.store.reserve_dispatch()
        assert ticket is not None
        limit = self.transport.MAX_DRAIN
        stale = b"0" * 32 + ticket.encode()[32:]
        self.channel.basic_get.side_effect = [
            (SimpleNamespace(delivery_tag=n), None, stale) for n in range(1, limit + 1)
        ]
        self.channel.basic_publish.side_effect = TimeoutError
        with pytest.raises(TimeoutError):
            self.transport.dispatch(ticket, self.store.dispatch_current)
        assert self.channel.basic_ack.call_count == limit
        assert self.channel.method_calls[-1][0] == "basic_publish"
        self.post.assert_not_called()

    def test_superseded_publisher_cannot_drain_a_new_generation(self) -> None:
        """Requeue rather than steal the new publisher's work."""
        ticket = self.send()
        self.channel.basic_get.return_value = SimpleNamespace(delivery_tag=1), None, ticket
        with pytest.raises(OSError, match="DISPATCH_SUPERSEDED"):
            self.transport.dispatch("0" * 32 + ticket.decode()[32:], self.store.dispatch_current)
        self.channel.basic_reject.assert_called_once_with(1, requeue=True)
        self.channel.basic_ack.assert_not_called()
        self.channel.basic_publish.assert_called_once()

    def test_paused_dispatch_still_honors_tickets(self) -> None:
        """Stop making reservations without losing an in-flight workflow."""
        ticket = self.send()
        self.dispatcher.enabled = False
        self.dispatcher.tick()
        self.post.assert_called_once_with()
        with pytest.raises(Failure, match="DURABLE_CLAIM_REQUIRED"):
            self.store.claim()
        self.channel.basic_get.return_value = SimpleNamespace(delivery_tag=1), None, ticket
        assert self.claim()["job_id"] == self.key

    def test_deadline_interrupts_setup_and_live_adapter(self) -> None:
        """The poll-loop timer aborts transport even without a blocked notification."""
        terminate = MagicMock()

        class FakeAdapter:
            """Minimal underlying Pika handshake and stream."""

            is_closed = False
            _terminate_stream = terminate

            @classmethod
            def create_connection(
                cls, _configs: object, opened: object, _loop: object, _workflow: object
            ) -> object:
                """Defer establishment until the test completes setup."""
                return opened

        self.driver.SelectConnection = FakeAdapter
        clock = self.transport.time
        loop = MagicMock()
        with patch.object(clock, "monotonic", return_value=10.0):
            remaining = 2.0
            adapter = self.transport.timed_adapter(clock.monotonic() + remaining)
            complete = adapter.create_connection([], MagicMock(), loop)
            delay, abort = loop.call_later.call_args.args
            assert delay == remaining
            with pytest.raises(TimeoutError):
                abort()
            complete(adapter())
            abort()
            terminate.assert_called_once()
            assert isinstance(terminate.call_args.args[0], TimeoutError)
            with pytest.raises(TimeoutError):
                self.transport.timed_adapter(9.0).create_connection([], MagicMock(), loop)

    def test_dispatch_has_one_shared_deadline(self) -> None:
        """Recovery and publication share the same absolute deadline."""
        with (
            patch.object(self.transport, "consume") as drain,
            patch.object(self.transport, "publish") as publish,
        ):
            self.transport.dispatch("fixture", lambda _: True)
        assert drain.call_args.kwargs["deadline"] == publish.call_args.kwargs["deadline"]
