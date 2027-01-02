import asyncio
import hashlib
import hmac
import json
import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from pamqp.commands import Basic
from sqlalchemy import select

from socrat_bot import amqp, app, db, wishlists
from socrat_bot.amqp_contract import LIMIT, POLICY, decode, encode
from socrat_bot.amqp_tables import inbox, outbox, principal
from socrat_bot.amqp_work import process, result
from socrat_bot.models import Base

SPI = "bot-spi"
ALERT = "bot-alerts"
WISH = "bot-wishlist"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/amqp.db")
    monkeypatch.setenv("TELEGRAM_OWNER_ID", "123")
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_Session", None)
    Base.metadata.create_all(db.engine())
    with db.session() as s:
        for ch, ops in POLICY.items():
            s.execute(
                principal.insert().values(
                    channel=ch,
                    scopes=" ".join(ops.values()).replace("cards:note", ""),
                    expires=time.time() + 3600,
                )
            )
    yield
    db.engine().dispose()


def command(op="listCards", payload=None, offset=0):
    now = datetime.now(UTC) + timedelta(seconds=offset)
    return {
        "v": 1,
        "id": str(uuid.uuid4()),
        "op": op,
        "payload": payload or {},
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=300)).isoformat(),
    }


def send(ch, d):
    asyncio.run(process(ch, d))
    with db.session() as s:
        return json.loads(
            s.scalar(select(outbox.c.result).order_by(outbox.c.seq.desc()))
        )


def test_off(monkeypatch):
    monkeypatch.delenv("BOT_AMQP_CHANNELS", raising=False)
    assert not amqp.start()[1]
    for value in ("unknown", "bot-spi,bot-spi", "bot-spi,"):
        monkeypatch.setenv("BOT_AMQP_CHANNELS", value)
        with pytest.raises(ValueError):
            amqp.channels()


def test_wire():
    d = command()
    p = Basic.Properties(
        message_id=d["id"],
        correlation_id=d["id"],
        content_type="application/json",
        delivery_mode=2,
    )
    raw = encode(d)
    assert decode(raw, p) == d
    for bad in [
        raw[:-1] + b',"v":1}',
        raw.replace(b"{}", b'{"a":1e999}'),
        raw.replace(b"{}", b'{"a":NaN}'),
        b" " * LIMIT + raw,
        encode(command(offset=70)),
        b"\xff",
    ]:
        with pytest.raises(ValueError):
            decode(bad, p)
    for field, value in [
        ("correlation_id", "x"),
        ("message_id", "x"),
        ("delivery_mode", 1),
        ("content_type", "text/plain"),
        ("reply_to", "work"),
    ]:
        old = getattr(p, field)
        setattr(p, field, value)
        with pytest.raises(ValueError):
            decode(raw, p)
        setattr(p, field, old)
    assert "result_too_large" in result(d, 200, data="x" * LIMIT)


def test_replay(store, monkeypatch):
    d = command()
    assert send(SPI, d)["data"] == {"cards": []}
    monkeypatch.setattr(app, "get_cards", lambda *a: pytest.fail("replayed"))
    assert send(SPI, d)["ok"]
    assert send(SPI, {**d, "payload": {"query": {}}})["status"] == 409
    assert send(ALERT, d)["status"] == 403
    assert send(SPI, command("addCardNote"))["status"] == 403
    assert send(SPI, command(offset=-400))["status"] == 410
    assert send(SPI, command(payload={"headers": {}}))["status"] == 422
    with db.session() as s:
        s.execute(principal.delete())
    assert send(SPI, d)["status"] == 403


def test_alerts_and_crash(store, monkeypatch):
    from socrat_bot import delivery

    fake = AsyncMock(side_effect=AssertionError("inline send"))
    monkeypatch.setattr(app, "dispatch_jobs", fake)

    def alert(status, owner=123, offset=0):
        return command(
            "postMessage",
            {
                "body": {
                    "chat_id": owner,
                    "alert": {
                        "labels": {"alertname": "CPU"},
                        "status": status,
                        "fingerprint": "abc",
                    },
                }
            },
            offset,
        )

    assert send(ALERT, alert("firing", 456))["status"] == 403
    assert send(SPI, alert("firing"))["status"] == 403
    d = alert("resolved")
    asyncio.run(process("bot-failures", d))
    asyncio.run(process("bot-failures", d))
    with db.session() as s:
        assert (
            len(
                s.execute(
                    select(inbox).where(inbox.c.id == d["id"], inbox.c.state == "done")
                ).all()
            )
            == 1
        )
    assert send("bot-failures", d)["ok"]
    assert send(ALERT, alert("firing", offset=-10))["status"] == 409
    fake.assert_not_awaited()
    second = alert("resolved")
    with monkeypatch.context() as patch:

        def crash(*args, **kwargs):
            raise asyncio.CancelledError

        patch.setattr(delivery, "submit_card", crash)
        with pytest.raises(asyncio.CancelledError):
            send(ALERT, second)
    asyncio.run(process(ALERT, second))
    assert send(ALERT, second)["ok"]


def test_confirm(store):
    d = command()
    send(SPI, d)
    wire = AsyncMock()
    wire.basic_publish.side_effect = [ConnectionError(), Basic.Nack(), Basic.Ack()]
    for error in [ConnectionError, RuntimeError]:
        with pytest.raises(error):
            asyncio.run(amqp.flush(SPI, wire))
    assert asyncio.run(amqp.flush(SPI, wire))
    assert not asyncio.run(amqp.flush(SPI, wire))
    assert send(SPI, d)["ok"]
    assert wire.basic_publish.call_args.kwargs["mandatory"]
    assert wire.basic_publish.call_args.kwargs["properties"].message_id == d["id"]


def test_wishlist(store, tmp_path, monkeypatch):
    monkeypatch.setattr(wishlists, "ROOT", tmp_path)
    monkeypatch.setattr(wishlists, "now", lambda: 1767225600000)
    for op, file, key, fields in [
        (
            "wishlistNotify",
            "key",
            b"n" * 32,
            {"id": "b" * 32, "created": 1767225600000},
        ),
        (
            "wishlistPair",
            "pairing",
            b"p" * 32,
            {"action": "status", "label": "Test", "version": ""},
        ),
    ]:
        (tmp_path / file).write_bytes(key)
        raw = encode({"subject": "a" * 64, "sent": 1767225600000, **fields})
        body = {"raw": raw.decode(), "signature": hmac.digest(key, raw, "sha256").hex()}
        assert send(WISH, command(op, {"body": body}))["ok"]
        body["raw"] += " "
        assert send(WISH, command(op, {"body": body}))["status"] == 401


def test_rotation(tmp_path, monkeypatch):
    monkeypatch.setattr(amqp, "ROOT", tmp_path)
    root = tmp_path / SPI
    root.mkdir()
    for i in ["a", "b"]:
        path = root / i
        path.mkdir()
        (path / "ca.crt").write_text(i)
        for k, v in {
            "HOST": "broker.test",
            "PORT": "5671",
            "VHOST": SPI,
            "USERNAME": "responder-" + SPI,
            "PASSWORD": i,
            "CA_SHA256": hashlib.sha256(i.encode()).hexdigest(),
        }.items():
            (path / ("RABBITMQ_" + k)).write_text(v)
        (root / "..data").unlink(missing_ok=True)
        (root / "..data").symlink_to(path)
        url, ca = amqp.projection(SPI)
        assert ca == i.encode() and url.password == i
    (path / "ca.crt").write_text("wrong")
    with pytest.raises(ValueError):
        amqp.projection(SPI)


def test_exhaustion(store, monkeypatch):
    monkeypatch.setattr(app, "get_cards", AsyncMock(side_effect=TimeoutError))
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    assert send(SPI, command())["error"]["code"] == "exhausted"
    with db.session() as s:
        assert s.scalar(select(inbox.c.attempts)) == 5


def test_receipt_barrier_survives_lease_loss(store):
    from socrat_bot import amqp_receipts
    from socrat_bot.amqp_tables import incident

    key = "test"
    with db.session() as s:
        s.execute(
            incident.insert().values(
                key=hashlib.sha256(key.encode()).hexdigest(),
                channel=ALERT,
                issued=time.time(),
                resolved=False,
            )
        )
        assert amqp_receipts.begin(s, key, 1, 123, "first")
    with db.session() as s:
        amqp_receipts.release(s, "second")
        assert not amqp_receipts.begin(s, key, 1, 123, "second")
        assert amqp_receipts.begin(s, key, 1, 123, "photo", 0)
        amqp_receipts.release(s, "first")
        assert amqp_receipts.begin(s, key, 1, 123, "third")


def test_concurrent_redelivery_postgres(monkeypatch):
    import os

    url = os.getenv("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("disposable PostgreSQL required")
    assert "test" in url
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_Session", None)
    Base.metadata.drop_all(db.engine())
    Base.metadata.create_all(db.engine())
    with db.session() as s:
        s.execute(
            principal.insert().values(
                channel=SPI, scopes="cards:read", expires=time.time() + 3600
            )
        )
    calls = []

    async def read(*args):
        calls.append(1)
        await asyncio.sleep(0.05)
        return {"cards": []}

    monkeypatch.setattr(app, "get_cards", read)
    d = command()

    async def race():
        await asyncio.gather(process(SPI, d), process(SPI, d))

    try:
        asyncio.run(race())
        assert calls == [1]
        with db.session() as s:
            rows = s.scalars(select(outbox.c.result)).all()
            assert len(rows) == 2 and rows[0] == rows[1]
    finally:
        Base.metadata.drop_all(db.engine())
        db.engine().dispose()


def test_ack_loss_and_dead_letter(store):
    from types import SimpleNamespace

    d = command()
    props = Basic.Properties(
        message_id=d["id"],
        correlation_id=d["id"],
        content_type="application/json",
        delivery_mode=2,
    )
    msg = SimpleNamespace(
        header=SimpleNamespace(properties=props), body=encode(d), delivery_tag=1
    )
    wire = AsyncMock()
    wire.basic_ack.side_effect = [ConnectionError(), None]
    with pytest.raises(ConnectionError):
        asyncio.run(amqp.handle(SPI, wire, msg))
    asyncio.run(amqp.handle(SPI, wire, msg))
    with db.session() as s:
        assert s.scalar(select(inbox.c.attempts)) == 1
        assert len(s.scalars(select(outbox.c.result)).all()) == 2
    msg.body = b"not JSON"
    asyncio.run(amqp.handle(SPI, wire, msg))
    wire.basic_reject.assert_awaited_once_with(1, requeue=False)


def test_retention_and_orphan(store):
    from socrat_bot.amqp_work import prune

    d = command()
    assert send(SPI, d)["ok"]
    with db.session() as s:
        s.execute(inbox.update().values(started=time.time() - 90000))
        s.execute(outbox.update().values(created=time.time() - 90000))
    prune()
    assert send(SPI, d)["error"]["code"] == "result_expired"
    with db.session() as s:
        assert all("cards" not in r for r in s.scalars(select(outbox.c.result)))
        s.execute(inbox.update().values(state="executing", started=time.time() - 301))
    prune()
    assert send(SPI, d)["error"]["code"] == "uncertain"


def test_backlog_collapses_before_telegram(store, monkeypatch):
    from socrat_bot import amqp_delivery, escalation
    from socrat_bot.models import AlertOutbox, User

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "42:fixture")
    with db.session() as s:
        s.add(
            User(
                telegram_id=123,
                role="owner",
                interested_in_alerts=True,
                alerts_approved=True,
                admin_level=10,
                receive_level=20,
            )
        )
    transport = AsyncMock(side_effect=AssertionError("premature send"))
    monkeypatch.setattr(escalation, "post_primary", transport)

    def post(status):
        d = command(
            "postMessage",
            {
                "body": {
                    "chat_id": 123,
                    "alert": {
                        "labels": {"alertname": "CPU", "severity": "critical"},
                        "status": status,
                    },
                }
            },
        )
        from socrat_bot.amqp_contract import authorize, prepare
        from socrat_bot.amqp_work import reserve

        where = (inbox.c.channel == ALERT) & (inbox.c.id == d["id"])
        reserve(ALERT, d, where)
        amqp_delivery.commit(ALERT, d, prepare(d, authorize(ALERT, d["op"])), where)
        return d

    commands = [post("firing") for _ in range(50)]
    with db.session() as s:
        active = s.scalars(select(AlertOutbox).where(~AlertOutbox.done)).all()
        assert len(active) == 1 and active[0].payload["critical"]
        assert (
            len(s.execute(select(inbox).where(inbox.c.state == "projected")).all())
            == 50
        )
        assert not s.scalar(select(outbox.c.result))
    commands.append(post("resolved"))
    asyncio.run(escalation.drain_one())
    for d in commands:
        asyncio.run(process(ALERT, d))
    with db.session() as s:
        assert not s.scalar(select(AlertOutbox.id).where(~AlertOutbox.done))
        assert len(s.execute(select(outbox)).all()) == 51
        assert not s.scalar(select(inbox.c.id).where(inbox.c.state != "done"))
    transport.assert_not_awaited()


def test_retry_exchange_requires_confirm_before_ack(monkeypatch):
    from socrat_bot.amqp_work import RetryOnBroker

    d = command("wishlistNotify", {})
    msg = NS(
        body=encode(d),
        delivery_tag=1,
        header=NS(
            properties=Basic.Properties(
                message_id=d["id"],
                correlation_id=d["id"],
                content_type="application/json",
                delivery_mode=2,
            )
        ),
    )
    monkeypatch.setattr(amqp, "process", AsyncMock(side_effect=RetryOnBroker))
    order = []

    async def publish(body, **kw):
        assert kw["mandatory"] and kw["exchange"] == "retry"
        assert kw["properties"].delivery_mode == 2
        assert decode(body, kw["properties"]) == d
        order.append("confirm")
        return Basic.Ack()

    wire = NS(
        basic_publish=publish,
        basic_ack=AsyncMock(side_effect=lambda _: order.append("ack")),
    )
    asyncio.run(amqp.handle("bot-wishlist", wire, msg))
    assert order == ["confirm", "ack"]
    wire.basic_publish = AsyncMock(return_value=Basic.Nack())
    with pytest.raises(ConnectionError):
        asyncio.run(amqp.handle("bot-wishlist", wire, msg))
    wire.basic_ack.assert_awaited_once()


def test_permanent_data_error_and_transient_db_failure(store, monkeypatch):
    from sqlalchemy.exc import DataError, OperationalError

    from socrat_bot import amqp_delivery

    ch = "bot-spi"
    with db.session() as s:
        s.execute(
            principal.update()
            .where(principal.c.channel == SPI)
            .values(scopes="cards:note")
        )
    d = command("addCardNote", {"body": {"key": "cpu", "text": "status"}})
    monkeypatch.setattr(
        amqp_delivery,
        "commit",
        lambda *_: (_ for _ in ()).throw(OperationalError("", [], Exception())),
    )
    with pytest.raises(OperationalError):
        send(ch, d)
    with db.session() as s:
        assert not s.scalar(select(outbox.c.result))
    monkeypatch.setattr(
        amqp_delivery,
        "commit",
        lambda *_: (_ for _ in ()).throw(DataError("", [], Exception())),
    )
    assert send(ch, d)["status"] == 422
    assert send(ch, d)["status"] == 422


def test_uninitialized_pairing_is_unavailable_not_attribute_error(monkeypatch):
    from fastapi import HTTPException

    from socrat_bot import identity

    class ColdBot:
        @property
        def username(self):
            raise RuntimeError("not initialized")

    monkeypatch.setattr(
        identity, "authenticate", lambda *_: (NS(action="connect"), b"k")
    )
    with pytest.raises(HTTPException) as err:
        identity.signed_request(b"", None, ColdBot())
    assert err.value.status_code == 503


def test_exact_note_receipt_not_just_newer_revision(store):
    from socrat_bot import delivery
    from socrat_bot.models import AlertOutbox, CardDelivery, Incident, TelegramCard

    with db.session() as s:
        s.add(Incident(key="CPU", status="firing", generation=1, level=10))
        s.add(
            TelegramCard(
                key="CPU",
                chat_id=123,
                message_id=123,
                generation=1,
                status="firing",
                text="Alert",
            )
        )
        s.add(
            CardDelivery(
                key="CPU",
                chat_id=123,
                generation=1,
                message_generation=1,
                revision=1,
                delivered_revision=1,
                text="Alert",
            )
        )
    audience, jobs = delivery.annotate_card("CPU", note="A")
    _, latest = delivery.annotate_card("CPU", note="B")
    with db.session() as s:
        state = s.get(CardDelivery, ("CPU", 123))
        state.delivered_revision = state.revision
        s.get(AlertOutbox, latest[0]).done = True
    assert delivery.delivered_copies("CPU", audience, jobs, exact=True) == []
    assert delivery.delivered_copies("CPU", audience, latest, exact=True) == [
        {"chat_id": 123, "message_id": 123}
    ]


def test_waiting_command_does_not_hold_connection_or_block_other_results(
    store, monkeypatch
):
    from socrat_bot import amqp_delivery
    from socrat_bot.amqp_contract import authorize, prepare
    from socrat_bot.amqp_work import reserve
    from socrat_bot.models import AlertOutbox, User

    with db.session() as s:
        s.add(
            User(
                telegram_id=123,
                role="owner",
                interested_in_alerts=True,
                alerts_approved=True,
                admin_level=10,
                receive_level=20,
            )
        )

    def stage():
        d = command(
            "postMessage",
            {
                "body": {
                    "chat_id": 123,
                    "alert": {"labels": {"alertname": "CPU"}, "status": "firing"},
                }
            },
        )
        d["issued_at"] = (datetime.now(UTC) - timedelta(minutes=6)).isoformat()
        where = (inbox.c.channel == ALERT) & (inbox.c.id == d["id"])
        reserve(ALERT, d, where)
        amqp_delivery.commit(ALERT, d, prepare(d, authorize(ALERT, d["op"])), where)
        with db.session() as s:
            item = s.scalar(select(AlertOutbox).where(~AlertOutbox.done))
            return d, item.id, item.available_at

    d, job, due = stage()
    second = stage()
    assert second[1:] == (job, due)
    checked = asyncio.Event()

    def check(*args):
        assert db.engine().pool.checkedout() == 0
        checked.set()

    monkeypatch.setattr(amqp_delivery, "check", check)

    async def exercise():
        task = asyncio.create_task(process(ALERT, d))
        try:
            await asyncio.wait_for(checked.wait(), 2)
            assert not task.done()
            await process(SPI, command())
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())
    with db.session() as s:
        assert s.scalars(select(outbox.c.channel)).all() == [SPI]
        assert (
            s.scalar(select(inbox.c.state).where(inbox.c.id == d["id"])) == "projected"
        )


def test_wishlist_signed_redelivery_after_backoff(store, monkeypatch, tmp_path):
    from telegram.error import RetryAfter

    from socrat_bot.amqp_work import RetryOnBroker
    from socrat_bot.models import IdentityLink, User, WishlistReceipt

    monkeypatch.setattr(wishlists, "ROOT", tmp_path)
    key = b"x" * 32
    (tmp_path / "key").write_bytes(key)
    now = wishlists.now()
    body = encode(
        {
            "id": "b" * 32,
            "subject": "c" * 64,
            "sent": now,
            "created": now,
            "title": "gift",
            "owner": "Alice",
        }
    )
    d = command(
        "wishlistNotify",
        {
            "body": {
                "raw": body.decode(),
                "signature": hmac.digest(key, body, "sha256").hex(),
            }
        },
    )
    with db.session() as s:
        s.add(
            IdentityLink(
                subject="c" * 64, telegram_id=101, linked_ms=now - 10, version="1"
            )
        )
        u = User(role="user", telegram_id=101, private_start_ms=now - 50)
        u.set_interest("wishlists", True)
        u.wishlist_since_ms = now - 20
        s.add(u)
    bot = NS(send_message=AsyncMock(side_effect=[RetryAfter(90), NS(message_id=77)]))
    monkeypatch.setattr(app, "ptb", NS(bot=bot, running=True))
    with pytest.raises(RetryOnBroker):
        send(WISH, d)
    monkeypatch.setattr(wishlists, "now", lambda: now + 91000)
    assert send(WISH, d)["data"]["status"] == "sent"
    assert send(WISH, d)["data"]["status"] == "sent"
    assert bot.send_message.await_count == 2
    with db.session() as s:
        assert s.get(WishlistReceipt, "b" * 32).message_id == 77


def test_stalled_work_does_not_block_independent_command(monkeypatch):
    async def run():
        queue = asyncio.Queue(4)
        seen = asyncio.Event()
        blocked = asyncio.Event()

        async def handler(ch, wire, msg):
            if msg == "paused":
                await blocked.wait()
            else:
                seen.set()

        monkeypatch.setattr(amqp, "handle", handler)
        workers = [
            asyncio.create_task(amqp.consume(SPI, None, queue)) for _ in range(2)
        ]
        try:
            await queue.put("paused")
            await queue.put("ready")
            await asyncio.wait_for(seen.wait(), 1)
            assert not blocked.is_set()
        finally:
            for task in workers:
                task.cancel()
            await asyncio.gather(*workers, return_exceptions=True)

    asyncio.run(run())


def test_overlong_spi_label_rejected_before_projection(store):
    d = command(
        "addCardLink",
        {
            "body": {
                "key": "cpu",
                "label": "x" * 33,
                "url": "https://example.org/incident",
            }
        },
    )
    assert send(SPI, d)["status"] == 422
    assert send(SPI, d)["status"] == 422
    with db.session() as s:
        assert s.execute(select(inbox.c.attempts, inbox.c.state)).one() == (1, "done")


def test_five_safe_attempts_no_mutation_replay(store, monkeypatch):
    from fastapi import HTTPException

    from socrat_bot import amqp_delivery

    attempts = []

    def fail(*args):
        attempts.append(1)
        raise HTTPException(503)

    monkeypatch.setattr(amqp_delivery, "commit", fail)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    d = command(
        "postMessage",
        {
            "body": {
                "chat_id": 123,
                "alert": {"labels": {"alertname": "CPU"}, "status": "firing"},
            }
        },
    )
    assert send(ALERT, d)["error"]["code"] == "exhausted"
    assert send(ALERT, d)["error"]["code"] == "exhausted"
    assert len(attempts) == 5


def test_optional_graph_database_error_preserves_alert(store, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from socrat_bot import graph_jobs, primary_graphs

    attempted = []

    def fail(*args, transaction):
        attempted.append(True)
        raise OperationalError("graph lock", {}, RuntimeError())

    monkeypatch.setattr(primary_graphs, "intent", lambda _: {"graph": True})
    monkeypatch.setattr(graph_jobs, "enqueue", fail)
    alert = {"labels": {"alertname": "CPU"}, "status": "resolved", "fingerprint": "abc"}
    d = command("postMessage", {"body": {"chat_id": 123, "alert": alert}})
    assert send(ALERT, d)["ok"]
    assert attempted == [True]


def test_local_wishlist_retry_preserves_verified_time(store, monkeypatch):
    from fastapi import HTTPException

    from socrat_bot import amqp_work

    seen = []
    handler = AsyncMock(side_effect=[HTTPException(503, "Retry later"), {"status": "sent"}])

    def prepare(*args, verified_at):
        seen.append(verified_at)
        return NS(fn=handler, args=())

    monkeypatch.setattr(amqp_work, "prepare", prepare)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    assert send(WISH, command("wishlistNotify"))["ok"]
    with db.session() as s:
        assert seen == [None, int(s.scalar(select(inbox.c.started)) * 1000)]


def test_recovery_uses_completed_projection(store):
    from socrat_bot.amqp_contract import authorize, prepare
    from socrat_bot.amqp_delivery import commit
    from socrat_bot.amqp_work import recover, reserve

    alert = {"labels": {"alertname": "CPU"}, "status": "resolved", "fingerprint": "abc"}
    d = command("postMessage", {"body": {"chat_id": 123, "alert": alert}})
    where = (inbox.c.channel == ALERT) & (inbox.c.id == d["id"])
    reserve(ALERT, d, where)
    commit(ALERT, d, prepare(d, authorize(ALERT, d["op"])), where)
    with db.session() as s:
        s.execute(inbox.update().values(started=time.time() - 301))
    recover(ALERT)
    with db.session() as s:
        assert json.loads(s.scalar(select(outbox.c.result)))["ok"]


def test_release_snapshots(store, monkeypatch):
    from socrat_bot import releases
    from socrat_bot.models import AlertOutbox, CardDelivery

    monkeypatch.setenv('BOT_DESTINATIONS', json.dumps({
        'version': 1, 'mode': 'forum', 'default': ['cluster.release'],
        'destinations': {'cluster.release': {'chat_id': -1001234567890, 'message_thread_id': 4}},
    }))
    monkeypatch.setenv('BOT_RELEASE_PROJECTS', json.dumps({
        'bot': {'repository': 'org/bot', 'destination': 'cluster.release'},
    }))
    body = {"project": 'bot', "run": 100, "number": 209, "sha": 'a' * 40, "attempt": 1, "stage": 'built'}
    assert send(SPI, command('releaseEvent', {'body': body}))['status'] == 403
    assert send('bot-releases', command('releaseEvent', {'body': dict(body, chat_id=1)}))['status'] == 422
    for stage in ['built', 'prestable', 'production', 'rollback']:
        event = releases.Release(**dict(body, stage=stage))
        with db.session() as s:
            targets, jobs, _ = releases.project(s, event)
            assert len(jobs) == len(targets) == 1 and targets[0] < 0
            assert s.get(AlertOutbox, jobs[0]).payload['key'] == event.key
    with db.session() as s:
        state = s.scalars(select(CardDelivery)).one()
        assert state.text == '<a href="https://github.com/org/bot/actions/runs/100/attempts/1">↩️ bot release 209 rolled back</a>'
    for stage, expected in [('built', '📦 bot release 209 built'), ('failed', '❌ bot release 209 failed'), ('production', '✅ bot release 209 in prod')]:
        assert releases.Release(**dict(body, stage=stage)).text() == expected
    assert send('bot-releases', command('releaseEvent', {'body': body}))['status'] == 409


def test_bounded_forum_expiry(store, monkeypatch):
    from socrat_bot.escalation import prepare_work
    from socrat_bot.models import AlertOutbox

    monkeypatch.setenv('BOT_BOUNDED_ALERTS', 'true')
    monkeypatch.setenv('BOT_DESTINATIONS', json.dumps({
        'version': 1, 'mode': 'forum', 'default': ['cluster.alerts'],
        'destinations': {'cluster.alerts': {'chat_id': -1001234567890, 'message_thread_id': 12}},
    }))
    alert = {'labels': {'alertname': 'Outage', 'severity': 'warning'}, 'spi_episode': 'b' * 64,
             'status': 'firing', 'fingerprint': 'a'}
    payload = {'body': {'chat_id': 123, 'alert': alert}}
    assert send(ALERT, command('postMessage', payload))['status'] == 403
    alert['labels']['severity'] = 'critical'
    assert send(ALERT, command('postMessage', payload, offset=-305))['status'] == 410
    from socrat_bot.amqp_contract import authorize, prepare
    from socrat_bot.amqp_delivery import commit
    from socrat_bot.amqp_work import reserve

    d = command('postMessage', payload)
    where = (inbox.c.channel == ALERT) & (inbox.c.id == d['id'])
    reserve(ALERT, d, where)
    commit(ALERT, d, prepare(d, authorize(ALERT, d['op'])), where)
    with db.session() as s:
        row = s.scalars(select(AlertOutbox)).one()
        assert row.payload['chat_id'] < 0 and not row.payload['silent_alert']
        assert row.payload['alert_deadline'] > time.time()
        row.payload = {**row.payload, 'alert_deadline': 1}
        key = row.id
    assert prepare_work(key) is None
    with db.session() as s:
        assert s.get(AlertOutbox, key).failure == 'expired'


def test_legacy_failure_audience_is_never_reused(store, monkeypatch):
    from socrat_bot.amqp_contract import authorize, prepare
    from socrat_bot.amqp_delivery import commit
    from socrat_bot.amqp_work import reserve
    from socrat_bot.models import AlertOutbox

    monkeypatch.setenv('BOT_DESTINATIONS', json.dumps({
        'version': 1, 'mode': 'forum', 'default': ['cluster.alerts'],
        'destinations': {'cluster.alerts': {'chat_id': -1001234567890, 'message_thread_id': 12}},
    }))
    alert = {'labels': {'alertname': 'N8nWorkflowExecutionFailed', 'severity': 'warning'}, 'status': 'firing'}
    d = command('postMessage', {'body': {'chat_id': 123, 'alert': alert}})
    ch = 'bot-failures'
    old = prepare(d, authorize(ch, d['op']))
    monkeypatch.setenv('BOT_BOUNDED_ALERTS', 'true')
    call = prepare(d, authorize(ch, d['op']))
    assert call.key != old.key
    where = (inbox.c.channel == ch) & (inbox.c.id == d['id'])
    reserve(ch, d, where)
    commit(ch, d, call, where)
    with db.session() as s:
        row = s.scalars(select(AlertOutbox)).one()
        assert row.payload['chat_id'] < 0 and row.payload['silent_alert'] and row.payload['key'] == call.key
