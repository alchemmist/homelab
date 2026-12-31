"""Explicit staging gate. Run in an isolated Python environment only."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import socket
import sqlite3
import ssl
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import HTTPServer
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from services.bot_publishers import service as publisher
from services.bot_publishers.contract import ALERTS, FAILURES, OWNER, encode
from services.bot_publishers.ledger import Ledger

from .lab import HOME, HOST, LANES, Lab, pika, wait

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


def access(lab: Lab) -> None:
    with (
        socket.create_connection((HOST, 5671)) as sock,
        pytest.raises(ssl.SSLCertVerificationError),
    ):
        ssl.create_default_context(cadata=lab.ca.decode()).wrap_socket(
            sock, server_hostname="wrong.invalid"
        )
    for lane in LANES:
        for responder in (False, True):
            user = ("responder-" if responder else "") + lane
            for denied in set(LANES) - {lane}:
                with pytest.raises(pika.exceptions.ProbableAccessDeniedError):
                    lab.login(denied, user)
            with lab.login(lane, user) as client:
                own, other = ("work", "results") if responder else ("results", "work")
                client.channel().basic_get(own)
                for queue in [other, "dead"]:
                    with pytest.raises(pika.exceptions.ChannelClosedByBroker) as exc:
                        client.channel().basic_get(queue)
                    assert exc.value.reply_code == 403
                with pytest.raises(pika.exceptions.ChannelClosedByBroker) as exc:
                    client.channel().queue_declare("forbidden")
                assert exc.value.reply_code == 403
                for denied in ("events" if responder else "responses", "failures", ""):
                    ch = client.channel()
                    ch.confirm_delivery()
                    with pytest.raises(pika.exceptions.ChannelClosedByBroker) as exc:
                        ch.basic_publish(denied, own, b"bad", mandatory=True)
                    assert exc.value.reply_code == 403
                ch = client.channel()
                ch.confirm_delivery()
                exchange = "responses" if responder else "events"
                with pytest.raises(pika.exceptions.UnroutableError):
                    ch.basic_publish(exchange, "unbound", b"bad", mandatory=True)
                ch.basic_publish(exchange, other, b"bad", mandatory=True)
    print("PASS: Wrong SAN, four vhosts, eight ACLs, mandatory returns")


FORUM = -1001234567890
DM = 123
START = "2026-01-02T03:04:05Z"
GROUP = {
    "externalURL": "https://example.invalid",
    "alerts": [
        {
            "labels": {"alertname": "CPU"},
            "status": "firing",
            "startsAt": START,
            "fingerprint": "test",
        }
    ],
}
FAILURE = {
    "chat_id": OWNER,
    "alert": {
        "labels": {
            "alertname": "N8nWorkflowExecutionFailed",
            "workflow_id": "job",
            "severity": "warning",
            "component": "n8n",
            "namespace": "automation",
        },
        "status": "firing",
        "startsAt": START,
        "fingerprint": "n8n-job-42",
    },
}


class Telegram:
    """Record actual send and edit requests without contacting Telegram."""

    def __init__(self) -> None:
        """Keep the PTB and Bot API transports entirely in memory."""
        self.sent: list[tuple[int, int]] = []
        self.edits: list[tuple[int, int]] = []
        self.username = "Test_bot"
        self.send_message = AsyncMock()

    def reply(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.telegram.org"
        body = json.loads(request.content)
        chat = body["chat_id"]
        if request.url.path.endswith("/sendMessage"):
            if chat == FORUM:
                assert body["message_thread_id"] == 17
            message = 100 + len(self.sent)
            self.sent.append((chat, message))
        else:
            assert request.url.path.endswith("/editMessageText")
            message = body["message_id"]
            assert (chat, message) in self.sent
            self.edits.append((chat, message))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": message}})


@contextmanager
def running(fn: Callable[[], object], stop: Callable[[], object]) -> Iterator[None]:
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(fn)
        try:
            yield
        finally:
            stop()
            future.result(timeout=22)


@contextmanager
def bot(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> Iterator[Telegram]:
    db, amqp, app, wishlists, contract, tables, models = (
        import_module("socrat_bot." + name)
        for name in ("db", "amqp", "app", "wishlists", "amqp_contract", "amqp_tables", "models")
    )
    fake = Telegram()
    transport = httpx.MockTransport(fake.reply)
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=transport, **kw))
    monkeypatch.setattr(app, "ptb", SimpleNamespace(bot=fake))
    monkeypatch.setattr(amqp, "ROOT", lab.path / "bot")
    monkeypatch.setattr(wishlists, "ROOT", lab.path)
    db.init_schema()
    with db.session() as s:
        for lane, ops in contract.POLICY.items():
            s.execute(
                tables.principal.insert().values(
                    channel=lane,
                    scopes=" ".join(ops.values()).replace("cards:note", ""),
                    expires=time.time() + 3600,
                )
            )
        for chat in [OWNER, DM]:
            u = models.User(
                telegram_id=chat,
                role="owner" if chat == OWNER else "user",
                alerts_approved=True,
                private_start_ms=1,
            )
            u.set_interest("alerts", True)
            s.add(u)
    stop = threading.Event()

    async def serve() -> None:
        group = amqp.start()
        await asyncio.to_thread(stop.wait)
        await amqp.shutdown(group)

    try:
        with running(lambda: asyncio.run(serve()), stop.set):
            wait(lambda: all(amqp.stats[ch, "up"] for ch in LANES))
            yield fake
    finally:
        db.engine().dispose()


@contextmanager
def publishing(lab: Lab, lane: str) -> Iterator[publisher.Runtime]:
    ledger = Ledger(lab.path / lane, lane)
    runtime = publisher.Runtime(ledger, admit=True)
    with (
        patch.object(publisher, "BROKER", lab.path / "producer" / lane),
        running(lambda: runtime.broker(pika), runtime.stop.set),
    ):
        wait(lambda: runtime.stats["up"])
        yield runtime


def submit(runtime: publisher.Runtime, path: str, raw: bytes) -> None:
    """Use authenticated publisher ingress over loopback, not a synthetic wire command."""
    token = runtime.ledger.path.with_suffix(".token")
    token.write_text(secrets.token_urlsafe(32))
    with (
        publisher.Server(("127.0.0.1", 0), publisher.Handler) as server,
        patch.object(publisher, "ACCESS", token),
        running(lambda: server.serve_forever(0.05), server.shutdown),
    ):
        server.runtime = runtime
        with httpx.Client(
            base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False
        ) as client:
            headers = {"Content-Type": "application/json"}
            assert client.post(path, content=raw, headers=headers).status_code == 401
            headers["X-Publisher-Token"] = token.read_text()
            assert client.post(path, content=raw, headers=headers).status_code == 202


def first(ledger: Ledger) -> sqlite3.Row:
    with ledger.tx() as db:
        row = db.execute("SELECT * FROM jobs ORDER BY seq LIMIT 1").fetchone()
        assert isinstance(row, sqlite3.Row)
        return row


def alerts(lab: Lab, fake: Telegram) -> Ledger:
    amqp = import_module("socrat_bot.amqp")
    db = import_module("socrat_bot.db")
    outbox = import_module("socrat_bot.amqp_tables").outbox
    with lab.login(ALERTS) as client, publishing(lab, ALERTS) as runtime:
        ledger = runtime.ledger
        admin = client.channel()
        admin.queue_unbind("work", "events", "work")
        submit(runtime, "/group", encode(GROUP))
        wait(lambda: runtime.stats["disconnects"])
        row = first(ledger)
        assert row["state"] == "pending" and not runtime.stats["confirmed"] and not fake.sent
        admin.queue_bind("work", "events", "work")
        admin.queue_unbind("results", "responses", "results")
        with ledger.tx() as store:
            store.execute("UPDATE jobs SET due=0")
        wait(lambda: runtime.stats["confirmed"])
        wait(lambda: amqp.stats[ALERTS, "disconnects"])
        with db.session() as s:
            assert s.scalar(
                import_module("sqlalchemy").select(outbox.c.result).filter_by(channel=ALERTS)
            )
        assert first(ledger)["state"] == "pending"
        assert {chat for chat, _ in fake.sent} == {FORUM, DM}
        admin.queue_bind("results", "responses", "results")
        wait(lambda: runtime.stats["results"])
        saved = first(ledger)
        assert saved["body"] == row["body"] and saved["attempts"] == 2
        assert ledger.status(row["id"]) == ("done", "sent")
        admin.confirm_delivery()
        admin.basic_publish(
            "events",
            "work",
            row["body"],
            properties=pika.BasicProperties(
                content_type="application/json",
                delivery_mode=2,
                message_id=row["id"],
                correlation_id=row["id"],
            ),
            mandatory=True,
        )
        wait(lambda: runtime.stats["duplicate"])
        assert len(fake.sent) == 2 and not fake.edits
        assert amqp.stats[ALERTS, "duplicate"] == 1

        def flushed() -> bool:
            with db.session() as s:
                return not s.scalar(import_module("sqlalchemy").select(outbox.c.result))

        wait(flushed)
        print("PASS: alerts producer return, responder return, durable retry and replay")
        return ledger


class ReceiptServer(HTTPServer):
    """Bind the SPI worker context to a local port only."""

    context: SimpleNamespace


def spi(lab: Lab, ledger: Ledger, fake: Telegram) -> None:
    service = import_module("service")
    bot_transport = import_module("bot_transport")
    from core import Store
    from telegram_delivery import Delivery

    store = Store(lab.path / "spi")
    delivery = Delivery(store, "", enabled=True, mode="amqp")
    commands = import_module("bot_commands").Commands(delivery.links)
    episode = first(ledger)["incident"]
    delivery.links.record_primary_publication(
        "job",
        episode,
        1,
        {
            "role": "primary",
            "kind": "issue",
            "issue_number": 1,
            "html_url": "https://github.com/alchemmist/homelab/issues/1",
        },
    )

    def applied() -> bool:
        bot_transport.tick(commands, "amqp")
        snapshot = delivery.links.snapshot(episode)
        assert snapshot
        return snapshot["state"] == "applied"

    with patch.object(bot_transport, "ROOT", lab.path / "producer" / "bot-spi"):
        wait(applied)
    with store.read_db() as s:
        assert [
            tuple(row)
            for row in s.execute("SELECT op,outcome FROM spi_bot_commands ORDER BY issued")
        ] == [("listCards", "found"), ("addCardLink", "applied")]
    assert sorted(fake.sent) == sorted(fake.edits)
    token = lab.path / "worker-token"
    token.write_text(os.environ["WORKER_TOKEN"])
    with (
        ReceiptServer(("127.0.0.1", 0), service.Handler) as server,
        patch.object(publisher, "SPI", token),
        running(server.serve_forever, server.shutdown),
    ):
        server.context = SimpleNamespace(store=store, delivery=delivery, dispatcher=delivery)
        lab.routes["spi-triage.automation.svc", 8080] = server.server_port
        job = ledger.next_receipt()
        assert job
        uid, payload = job
        publisher.forward(payload)
        with ledger.tx() as retry:
            retry.execute("UPDATE jobs SET spi_due=0 WHERE id=?", (uid,))
        restart = publisher.Runtime(Ledger(ledger.path, ALERTS), admit=False)
        with running(restart.spi, restart.stop.set):
            wait(lambda: not restart.ledger.gauges()["spi_pending"])
        assert first(ledger)["spi_attempts"] == 2 and not restart.stats["spi_errors"]
    with store.read_db() as s:
        rows = s.execute(
            "SELECT chat_id,message_id FROM telegram_receipts WHERE episode=?", (episode,)
        ).fetchall()
        assert sorted(tuple(r) for r in rows) == sorted(fake.sent)
    print("PASS: SPI listCards + addCardLink, DM/forum copies edited, restart after SPI ack loss")


def failures(lab: Lab, fake: Telegram) -> None:
    with publishing(lab, FAILURES) as runtime:
        submit(runtime, "/failure", encode(FAILURE))
        wait(lambda: runtime.stats["results"])
        assert first(runtime.ledger)["outcome"] == "sent"
        assert len(fake.sent) == 4
        assert {chat for chat, _ in fake.sent[2:]} == {DM, FORUM}
        assert not runtime.ledger.next_receipt()
    print("PASS: dedicated failures channel")


def wishlist(lab: Lab, fake: Telegram, monkeypatch: pytest.MonkeyPatch) -> None:
    bot_amqp, pairing, worker, notifications, db = (
        import_module("app." + name)
        for name in ("bot_amqp", "pairing", "notification_worker", "notifications", "db")
    )
    identity = import_module("socrat_bot.identity")
    botdb = import_module("socrat_bot.db")
    monkeypatch.setattr(pairing, "KEY", lab.path / "pairing")
    monkeypatch.setattr(worker, "SIGNING_KEY", lab.path / "key")
    for key in [pairing.KEY, worker.SIGNING_KEY]:
        key.write_bytes(secrets.token_bytes(32))
    monkeypatch.setattr(bot_amqp, "ROOT", lab.path / "producer" / "bot-wishlist")
    db.connect(lab.path / "wishlist.sqlite").close()
    with running(worker.run, lambda: lab.project("bot-wishlist")):
        user = {"sub": "test", "username": "Bob"}
        result = pairing.execute(pairing.Command(action="connect"), os.environ["OIDC_ISSUER"], user)
        assert result["pending"] and result["qr"]
        with botdb.session() as s:
            assert identity.prompt(s, DM, result["url"].split("wl_")[1])[1]
        assert identity.decide(DM, "yes", result["version"]).startswith("Wishlist connected")
        status = pairing.execute(pairing.Command(action="status"), os.environ["OIDC_ISSUER"], user)
        assert status["linked"] and status["enabled"]
        with notifications.transaction(True) as s:
            s.execute(
                "INSERT INTO users (id,sub,username) VALUES (1,'test','Bob'),(2,'other','Alice')"
            )
            s.execute("INSERT INTO saved_wishlists VALUES (1,2)")
            s.execute("INSERT INTO items (id,owner_id,title) VALUES (1,2,'Tea ☃')")
            notifications.enqueue(s, 1, 2, 1)

        def settled() -> bool:
            with notifications.transaction() as s:
                return not s.execute("SELECT 1 FROM wishlist_outbox").fetchone()

        wait(settled)
        with notifications.transaction() as s:
            assert [
                r["outcome"]
                for r in s.execute("SELECT * FROM wishlist_bot_commands ORDER BY issued")
            ] == ["ok", "ok", "sent"]
        fake.send_message.assert_awaited_once()
        assert fake.send_message.call_args.kwargs["chat_id"] == DM
    print("PASS: signed Wishlist pairing, status and notification")


def dead(lab: Lab) -> None:
    for lane in LANES:
        with lab.login(lane) as client:
            ch = client.channel()
            reasons = []
            for _ in range(2):
                _method, props, body = ch.basic_get("dead", auto_ack=True)
                assert props and body == b"bad"
                entry = props.headers["x-death"][0]
                assert entry["reason"] == "rejected"
                reasons.append(entry["queue"])
            assert set(reasons) == {"work", "results"}
            for queue in ("work", "results", "dead"):
                assert not ch.queue_declare(queue, passive=True).method.message_count
    print("PASS: all eight malformed inputs rejected to operator-only dead queues")


def recovery(lab: Lab, fake: Telegram) -> None:
    amqp = import_module("socrat_bot.amqp")
    db = import_module("socrat_bot.db")
    principal = import_module("socrat_bot.amqp_tables").principal
    with publishing(lab, FAILURES) as runtime:
        with lab.login(FAILURES) as client:
            admin = client.channel()
            lab.rotate()
            before = amqp.stats[FAILURES, "disconnects"]
            lab.project(FAILURES, True)
            wait(lambda: amqp.stats[FAILURES, "disconnects"] > before)
            assert not amqp.stats[FAILURES, "up"]
            assert runtime.accept("/failure", encode(FAILURE).replace(b"job-42", b"job-43")) == 202
            wait(lambda: runtime.stats["confirmed"])
            assert admin.queue_declare("work", passive=True).method.message_count == 1
        with runtime.ledger.tx() as store:
            row = store.execute("SELECT * FROM jobs WHERE state='pending'").fetchone()
        assert row and row["attempts"] == 1
        lab.replace()
        wait(lambda: runtime.stats["disconnects"])
        wait(lambda: all(amqp.stats[ch, "up"] for ch in LANES), 40)
        wait(lambda: runtime.stats["results"], 35)
        assert runtime.ledger.status(row["id"]) == ("done", "sent")
        with runtime.ledger.tx() as store:
            done = store.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()
            assert done["attempts"] >= 2 and done["body"] == row["body"]
        assert sorted(fake.sent) == sorted(fake.edits)
        with db.session() as s:
            s.execute(principal.delete().where(principal.c.channel == FAILURES))
        assert runtime.accept("/failure", encode(FAILURE).replace(b"job-42", b"job-44")) == 202
        wait(lambda: runtime.stats["results"] == 2)
        with runtime.ledger.tx() as store:
            held = store.execute("SELECT outcome FROM jobs WHERE state='held'").fetchone()
            assert held["outcome"] == "forbidden"
        assert len(fake.sent) == len(fake.edits) == 4
    print("PASS: broker loss after confirm, new trust and credentials, replay, revoked grant held")


def test_rehearsal(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    bot_root = Path(os.environ["STAGE_BOT"]).resolve(strict=True)
    wishlist_root = Path(os.environ["STAGE_WISHLIST"]).resolve(strict=True)
    monkeypatch.syspath_prepend(str(bot_root / "src"))
    monkeypatch.syspath_prepend(str(wishlist_root))
    monkeypatch.syspath_prepend(str(HOME / "services/spi/backend"))
    old_mask = os.umask(0o077)
    request.addfinalizer(lambda: os.umask(old_mask))
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    request.addfinalizer(lambda: logging.disable(previous))
    with tempfile.TemporaryDirectory() as directory, Lab(Path(directory)).run(monkeypatch) as lab:
        access(lab)
        env = dict(
            DATABASE_URL=lab.db_url,
            ALEMBIC_INI=str(bot_root / "alembic.ini"),
            TELEGRAM_OWNER_ID=str(OWNER),
            BOT_AMQP_CHANNELS=",".join(LANES),
            TELEGRAM_BOT_TOKEN="fake",
            BOT_DESTINATIONS=json.dumps(
                dict(
                    version=1,
                    mode="mixed",
                    exclude_dm=[OWNER],
                    destinations={"test.alerts": dict(chat_id=FORUM, message_thread_id=17)},
                    default=["test.alerts"],
                )
            ),
            DATA_DIR=directory,
            WORKER_TOKEN=secrets.token_urlsafe(32),
            WISHLIST_BOT_TRANSPORT="amqp",
            WISHLIST_NOTIFICATIONS="1",
            OIDC_ISSUER="https://issuer.invalid",
        )
        with patch.dict(os.environ, env, clear=True), bot(lab, monkeypatch) as fake:
            ledger = alerts(lab, fake)
            spi(lab, ledger, fake)
            failures(lab, fake)
            wishlist(lab, fake, monkeypatch)
            dead(lab)
            recovery(lab, fake)
