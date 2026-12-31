"""Offline bot-spi contract tests against the actual store and a fake wire."""

import hashlib
import importlib
import json
import sqlite3
import sys
import tempfile
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, override
from unittest.mock import MagicMock, patch

import pytest

if TYPE_CHECKING:
    from services.spi.backend.bot_commands import LIFETIME, MAX_BYTES, Commands
    from services.spi.backend.core import Store
    from services.spi.backend.telegram_delivery import Delivery
else:
    from bot_commands import LIFETIME, MAX_BYTES, Commands
    from core import Store
    from telegram_delivery import Delivery

EPISODE = "a" * 64
KEY = "incident/spi/" + EPISODE
COPY = {"chat_id": -123, "message_id": 9}
CARD = {"episode": EPISODE, "immutable_key": True, "key": KEY, "copies": [COPY]}
SUCCESS = {"key": KEY, "updated": [COPY], "pending": []}
URL = "https://github.com/alchemmist/homelab/issues/1"


def result(identifier: str, data: object, op: str = "addCardLink") -> bytes:
    """Use the bot v1 result envelope, not HTTP progress or desired state."""
    return json.dumps(
        {"v": 1, "id": identifier, "op": op, "ok": True, "status": 200, "data": data}
    ).encode()


class BotCommandTests(unittest.TestCase):
    """Restart, rollback, poison, receipt races and publish/ACK uncertainty."""

    @override
    def setUp(self) -> None:
        """Create a fresh durable publication with no inbound callback yet."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "db"
        self.now = 1800000000.0
        self.restart()
        self.publish(1)
        self.driver = MagicMock()
        modules = patch.dict(sys.modules, pika=self.driver)
        modules.start()
        self.addCleanup(modules.stop)
        self.transport = importlib.import_module("bot_transport")
        self.channel = MagicMock()
        self.channel.basic_get.return_value = (None, None, None)
        connection = patch.object(self.transport, "connection")
        connection.start().return_value.__enter__.return_value.channel.return_value = self.channel
        self.addCleanup(connection.stop)

    def restart(self) -> None:
        """Reopen all state without carrying any in-memory deliveries forward."""
        self.store = Store(self.path)
        self.delivery = Delivery(self.store, "", enabled=True, mode="amqp")
        self.commands = Commands(self.delivery.links, lambda: self.now)

    def publish(self, revision: int) -> None:
        """Execute the same guarded publication write as the SPI engine."""
        self.delivery.links.record_primary_publication(
            "job" + str(revision),
            EPISODE,
            revision,
            {"role": "primary", "kind": "issue", "issue_number": 1, "html_url": URL},
        )

    def link(self) -> dict[str, object]:
        """Read the desired state from a separate transaction."""
        snapshot = self.delivery.links.snapshot(EPISODE)
        assert snapshot
        return snapshot

    def command(self, identifier: str) -> dict[str, object]:
        """Read a committed ledger entry, independently of any broker action."""
        with self.store.read_db() as db:
            return dict(
                db.execute("SELECT * FROM spi_bot_commands WHERE id=?", (identifier,)).fetchone()
            )

    def prepare(self) -> tuple[str, bytes]:
        """Require exactly one available request."""
        attempt = self.commands.prepare("amqp")
        assert attempt
        return attempt

    def test_discovery_to_link_and_receipt(self) -> None:
        """Lookup commits only identity; confirmed publication alone cannot mark applied."""
        identifier, raw = self.prepare()
        command = json.loads(raw)
        assert set(command) == {"v", "id", "op", "issued_at", "expires_at", "payload"}
        assert str(uuid.UUID(identifier)) == command["id"]
        assert command["op"] == "listCards"
        assert command["v"] == 1
        assert command["payload"] == {"query": {"episode": EPISODE, "status": "all"}}
        assert datetime.fromisoformat(command["issued_at"]).timestamp() == self.now
        assert datetime.fromisoformat(command["expires_at"]).timestamp() == self.now + LIFETIME
        assert not self.commands.accept(
            identifier, result(identifier, {"cards": [{**CARD, "key": "wrong"}]}, "listCards")
        )
        found = result(identifier, {"cards": [{**CARD, "note": "private"}]}, "listCards")
        assert self.commands.accept(identifier, found)
        self.restart()
        assert self.commands.accept(identifier, found)
        identifier, raw = self.prepare()
        assert json.loads(raw)["payload"] == {
            "body": {
                "key": KEY,
                "expected_copies": [COPY],
                "label": "SPI",
                "url": URL,
                "revision": 1,
            }
        }
        assert self.link()["state"] == "pending"
        assert not self.commands.accept(
            identifier, result(identifier, {"key": KEY, "updated": [COPY]})
        )
        assert self.commands.accept(identifier, result(identifier, SUCCESS))
        assert self.command(identifier)["request"] is None
        assert self.link()["state"] == "applied"
        assert self.commands.prepare("amqp") is None

    def test_crash_replay_drain_and_expiry(self) -> None:
        """A delivery without a terminal receipt retains bytes then fences HTTP."""
        self.delivery.receipt({"episode": EPISODE}, CARD)
        assert self.commands.prepare("drain") is None
        attempt = self.prepare()
        self.restart()
        assert self.commands.prepare("amqp") is None
        self.now += 60
        assert self.commands.prepare("paused") is None
        assert self.commands.prepare("drain") == attempt
        self.now += LIFETIME
        self.commands.sweep()
        assert self.commands.prepare("amqp") is None
        assert self.command(attempt[0])["outcome"] == "result_missing"
        assert self.commands.accept(attempt[0], result(attempt[0], SUCCESS))
        assert self.command(attempt[0])["state"] == "held"
        assert self.link()["state"] == "pending"
        with pytest.raises(ValueError, match="RECONCILIATION_REQUIRED"):
            Delivery(self.store, "unused", mode="http", enabled=True)

    def test_http_handoff_quarantines_only_unresolved_edits(self) -> None:
        """Lease age, restart and a later revision cannot authorize a second transport."""
        errors = [
            "COPIES_PENDING",
            "DELIVERY_UNKNOWN",
            "BOT_HTTP_ERROR",
            "CARD_NOT_READY",
        ]
        episodes = [str(index) * 64 for index in range(len(errors) + 1)]
        with self.store.db() as db:
            for index, episode in enumerate(episodes):
                db.execute(
                    "INSERT INTO spi_links(episode,event_key,revision,url,attempts,"
                    "error,lease,owner) "
                    "VALUES(?, 'job', 1, ?, 1, ?, ?, ?)",
                    (
                        episode,
                        URL,
                        errors[index] if index < len(errors) else None,
                        1 if index == len(errors) else 0,
                        "expired" if index == len(errors) else None,
                    ),
                )
        for episode in episodes:
            card = {**CARD, "episode": episode, "key": "incident/spi/" + episode}
            assert self.delivery.receipt({"episode": episode}, card)
        before = [self.delivery.links.snapshot(episode) for episode in episodes]
        Delivery(self.store, "", enabled=True, mode="paused")
        self.restart()
        assert before == [self.delivery.links.snapshot(episode) for episode in episodes]
        with self.store.read_db() as db:
            held = db.execute(
                "SELECT episode FROM spi_bot_commands WHERE state='held' AND outcome='http_review' "
                "AND attempts=0 AND request IS NULL ORDER BY episode"
            ).fetchall()
        assert [row[0] for row in held] == episodes
        assert self.commands.prepare("drain") is None
        self.delivery.links.record_primary_publication(
            "new",
            episodes[0],
            2,
            {"role": "primary", "kind": "issue", "issue_number": 1, "html_url": URL},
        )
        _, raw = self.prepare()
        assert json.loads(raw)["payload"]["query"]["episode"] == EPISODE
        assert self.commands.prepare("amqp") is None
        with pytest.raises(ValueError, match="RECONCILIATION_REQUIRED"):
            Delivery(self.store, "unused", mode="http", enabled=True)

    def test_http_receipt_wait_is_not_a_submission(self) -> None:
        """Unsent desired work retains its original due time and discovery path."""
        with self.store.db() as db:
            db.execute(
                "UPDATE spi_links SET attempts=4,error='WAIT_RECEIPT',available=? WHERE episode=?",
                (self.now + 60, EPISODE),
            )
        self.restart()
        assert json.loads(self.prepare()[1])["op"] == "listCards"
        assert self.link()["available"] == self.now + 60

    def test_terminal_uncertainty_never_mints_new_identity(self) -> None:
        """An ambiguous Telegram outcome blocks even a later desired revision."""
        self.delivery.receipt({"episode": EPISODE}, CARD)
        identifier, _ = self.prepare()
        raw = json.dumps(
            {
                "v": 1,
                "id": identifier,
                "op": "addCardLink",
                "ok": False,
                "status": 503,
                "error": {"code": "uncertain"},
            }
        ).encode()
        assert self.commands.accept(identifier, raw)
        self.restart()
        assert self.commands.accept(identifier, raw)
        assert not self.commands.accept(identifier, result(identifier, SUCCESS))
        self.publish(2)
        self.now += LIFETIME
        self.commands.sweep()
        assert self.commands.prepare("amqp") is None
        assert self.command(identifier)["outcome"] == "uncertain"
        assert self.link()["state"] == "pending"

    def test_receipt_write_rolls_back_with_failed_command_commit(self) -> None:
        """A fault between business state and settlement cannot leave a partial receipt."""
        identifier, _ = self.prepare()
        found = result(identifier, {"cards": [CARD]}, "listCards")
        save = self.delivery.links.record_card_receipt

        def interrupted(episode: str, receipt: dict[str, object], connection: object) -> None:
            """Fail after the receipt insert, while still holding the writer lease."""
            save(episode, receipt, connection)
            raise sqlite3.DatabaseError

        with (
            patch.object(self.delivery.links, "record_card_receipt", interrupted),
            pytest.raises(sqlite3.DatabaseError),
        ):
            self.commands.accept(identifier, found)
        self.restart()
        assert self.command(identifier)["state"] == "pending"
        with self.store.read_db() as db:
            assert not db.execute("SELECT 1 FROM spi_card_receipts").fetchone()
        assert self.commands.accept(identifier, found)
        assert self.command(identifier)["state"] == "done"

    def test_revision_and_callback_races(self) -> None:
        """Old results cannot acknowledge a new URL revision or a growing copy set."""
        self.delivery.receipt({"episode": EPISODE}, CARD)
        identifier, _ = self.prepare()
        self.publish(2)
        assert self.commands.prepare("amqp") is None
        assert self.commands.accept(identifier, result(identifier, SUCCESS))
        assert self.link()["state"] == "pending"
        second, _ = self.prepare()
        extra = {"chat_id": -123, "message_id": 11}
        self.delivery.receipt({"episode": EPISODE}, {**CARD, "copies": [extra]})
        assert self.commands.accept(second, result(second, SUCCESS))
        third, _ = self.prepare()
        assert self.commands.accept(third, result(third, {**SUCCESS, "pending": [extra]}))
        assert self.link()["error"] == "COPIES_PENDING"
        self.restart()
        self.now += 3600
        next_id, _ = self.prepare()
        assert next_id != third
        assert self.commands.accept(next_id, result(next_id, {**SUCCESS, "updated": [COPY, extra]}))
        assert self.link()["state"] == "applied"

    def test_wire_confirm_and_crash_before_ack(self) -> None:
        """A returned publication retries immutable bytes; lost ACK reuses one receipt."""
        self.delivery.receipt({"episode": EPISODE}, CARD)
        self.channel.basic_publish.side_effect = TimeoutError
        with pytest.raises(TimeoutError):
            self.transport.tick(self.commands, "amqp")
        args, kwargs = self.channel.basic_publish.call_args
        assert args[:2] == ("events", "work")
        assert kwargs == {"mandatory": True}
        identifier = json.loads(args[2])["id"]
        assert self.command(identifier)["request"] == args[2].decode()
        self.driver.BasicProperties.assert_called_once_with(
            content_type="application/json",
            delivery_mode=2,
            message_id=identifier,
            correlation_id=identifier,
        )
        self.channel.confirm_delivery.assert_called_once_with()
        self.channel.basic_get.assert_called_once_with("results", auto_ack=False)
        self.restart()
        self.now += 60
        self.channel.basic_publish.side_effect = None
        self.transport.tick(self.commands, "amqp")
        assert self.channel.basic_publish.call_args.args[2] == args[2]
        props = SimpleNamespace(**self.driver.BasicProperties.call_args.kwargs, reply_to=None)
        delivery = SimpleNamespace(delivery_tag=1), props, result(identifier, SUCCESS)
        self.channel.basic_get.return_value = delivery
        with (
            patch.object(self.commands, "accept", side_effect=sqlite3.DatabaseError),
            pytest.raises(sqlite3.DatabaseError),
        ):
            self.transport.tick(self.commands, "paused")
        self.channel.basic_ack.assert_not_called()
        self.channel.basic_reject.assert_not_called()
        self.channel.basic_ack.side_effect = TimeoutError
        with pytest.raises(TimeoutError):
            self.transport.tick(self.commands, "paused")
        assert self.command(identifier)["state"] == "done"
        assert self.link()["state"] == "applied"
        self.restart()
        self.channel.basic_ack.side_effect = None
        self.channel.basic_get.side_effect = [delivery, (None, None, None)]
        self.transport.tick(self.commands, "paused")
        assert [x.args for x in self.channel.basic_ack.call_args_list] == [(1,), (1,)]

    def test_poison_and_unrelated_results(self) -> None:
        """Reject parser, envelope, correlation and operation failures, never overwrite."""
        identifier, _ = self.prepare()
        good = result(identifier, {"cards": []}, "listCards")
        props = SimpleNamespace(
            content_type="application/json",
            delivery_mode=2,
            reply_to=None,
            message_id=identifier,
            correlation_id=identifier,
        )
        tag = SimpleNamespace(delivery_tag=1)
        malformed = [
            good.replace(b'{"v":', b'{"v":1,"v":'),
            b" " * (MAX_BYTES + 1),
            b"\xff",
            good.replace(b"[]", b"[NaN]"),
            result(identifier, SUCCESS),
            good.replace(b'"ok": true', b'"ok": 1'),
        ]
        self.channel.basic_get.side_effect = [
            *((tag, props, body) for body in malformed),
            (tag, SimpleNamespace(**{**vars(props), "correlation_id": "wrong"}), good),
            (None, None, None),
        ]
        self.transport.tick(self.commands, "paused")
        assert self.channel.basic_reject.call_count == len(malformed) + 1
        self.channel.basic_reject.assert_called_with(1, requeue=False)
        self.channel.basic_ack.assert_not_called()
        assert self.command(identifier)["state"] == "pending"
        assert self.commands.accept(identifier, good)
        assert self.commands.prepare("amqp") is None
        self.now += 60
        assert self.prepare()[0] != identifier

    def test_projection_pins_channel_ca_and_generation(self) -> None:
        """Reload one coherent projection on every bounded connection."""
        root = self.path.parent
        with (
            patch.object(self.transport, "ROOT", root),
            patch.object(self.transport.ssl, "create_default_context") as tls,
        ):
            for version in ("one", "two"):
                current = root / version
                current.mkdir()
                values = {
                    "ca.crt": version,
                    "RABBITMQ_CA_SHA256": hashlib.sha256(version.encode()).hexdigest(),
                    "RABBITMQ_HOST": self.transport.HOST,
                    "RABBITMQ_PORT": "5671",
                    "RABBITMQ_USERNAME": "bot-spi",
                    "RABBITMQ_PASSWORD": version,
                    "RABBITMQ_VHOST": "bot-spi",
                }
                for name, value in values.items():
                    (current / name).write_text(value)
                (root / "..data").unlink(missing_ok=True)
                (root / "..data").symlink_to(current)
                self.transport.parameters()
                tls.assert_called_with(cadata=version)
                self.driver.SSLOptions.assert_called_with(tls.return_value, self.transport.HOST)
                self.driver.PlainCredentials.assert_called_with("bot-spi", version)
                (current / "RABBITMQ_VHOST").write_text("spi-triage")
                with pytest.raises(ValueError, match="INVALID_BOT_PROJECTION"):
                    self.transport.parameters()
                (current / "RABBITMQ_VHOST").write_text("bot-spi")
                (current / "ca.crt").write_text("changed")
                with pytest.raises(ValueError, match="INVALID_BOT_PROJECTION"):
                    self.transport.parameters()

    def test_exclusive_public_http_rollback(self) -> None:
        """Rollback preserves HTTPS bearer and disabled proxies, without an AMQP fallback."""
        with patch("telegram_delivery.urllib.request.build_opener") as opener:
            with pytest.raises(ValueError, match="INVALID_BOT_PATH"):
                self.delivery.request("GET", "/v1/cards")
            opener.assert_not_called()
            http = Delivery(self.store, "fixture", enabled=True, mode="http")
            response = opener.return_value.open.return_value.__enter__.return_value
            response.status, response.read.return_value = 200, b"{}"
            assert http.request("GET", "/v1/cards") == (200, {})
            request = opener.return_value.open.call_args.args[0]
            assert request.full_url == "https://bot.socrat.alchemmist.xyz/api/v1/cards"
            assert request.get_header("Authorization") == "Bearer fixture"
            assert opener.call_args.args[0].proxies == {}
        with pytest.raises(ValueError, match="INVALID_BOT_TRANSPORT"):
            Delivery(self.store, "fixture", mode="both", enabled=True)
