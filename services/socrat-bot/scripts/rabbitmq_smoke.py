"""PYTHONPATH=src python scripts/rabbitmq_smoke.py (disposable socrat-pr15-rmq only).

Exercise the real handler and outbox with temporary SQLite and private durable
RabbitMQ topology. Check persistent delivery mode, not broker restart recovery.
"""

import asyncio
import os
import time
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from tempfile import TemporaryDirectory
from uuid import uuid4

import aiormq
from pamqp.commands import Basic
from sqlalchemy import select

from socrat_bot import amqp, db
from socrat_bot.amqp_contract import decode, encode, loads
from socrat_bot.amqp_tables import inbox, outbox, principal
from socrat_bot.amqp_work import process
from socrat_bot.models import Base

PORT = int(os.getenv("TEST_RABBIT_PORT", "35801"))
if not 1 <= PORT <= 65535:
    raise ValueError("Invalid TEST_RABBIT_PORT")
BROKER = f"amqp://guest:guest@127.0.0.1:{PORT}/"
SPI = "bot-spi"


async def enqueue(wire, exchange):
    now = datetime.now(UTC)
    command = {
        "v": 1,
        "id": str(uuid4()),
        "op": "listCards",
        "payload": {},
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=5)).isoformat(),
    }
    receipt = await wire.basic_publish(
        encode(command),
        exchange=exchange,
        routing_key="work",
        mandatory=True,
        properties=Basic.Properties(
            content_type="application/json",
            message_id=command["id"],
            correlation_id=command["id"],
            delivery_mode=2,
        ),
    )
    assert isinstance(receipt, Basic.Ack)
    return command


async def consume(conn, work):
    wire = await conn.channel()
    deliveries = asyncio.Queue()
    await wire.basic_qos(prefetch_count=1)
    await wire.basic_consume(work, deliveries.put, no_ack=False)
    return wire, deliveries


def pending():
    with db.session() as tx:
        return tx.scalars(select(outbox.c.result).order_by(outbox.c.seq)).all()


async def check_intake(conn, work, first, second):
    wire, deliveries = await consume(conn, work)
    msg = await deliveries.get()
    assert not msg.delivery.redelivered
    received = decode(msg.body, msg.header.properties)
    assert received == first
    # Broker-side ready count, not a timing assumption about the callback.
    state = await wire.queue_declare(work, passive=True)
    assert state.message_count == 1 and deliveries.empty()
    await process(SPI, received)
    (original,) = pending()
    await wire.close()  # committed but no Basic.Ack

    wire, deliveries = await consume(conn, work)
    for command, redelivered in [(first, True), (second, False)]:
        msg = await deliveries.get()
        assert msg.delivery.redelivered == redelivered
        assert decode(msg.body, msg.header.properties) == command
        await amqp.handle(SPI, wire, msg)
    await wire.close()
    with db.session() as tx:
        assert tx.scalars(select(inbox.c.attempts)).all() == [1, 1]
    rows = pending()
    assert len(rows) == 3 and rows[0] == rows[1] == original
    for raw, command in zip(rows, [first, first, second], strict=True):
        result = loads(raw)
        assert result["id"] == command["id"] and result["ok"]
    return rows


class ConfirmLost(Exception):
    pass


class Publisher:
    """Namespace the app's fixed exchange; optionally lose a real broker ACK."""

    def __init__(self, wire, responses, lose_confirm=False):
        self.wire = wire
        self.responses = responses
        self.lose_confirm = lose_confirm

    async def basic_publish(self, body, *, exchange, **kwargs):
        assert exchange == "responses" and kwargs["mandatory"]
        receipt = await self.wire.basic_publish(body, exchange=self.responses, **kwargs)
        assert isinstance(receipt, Basic.Ack)
        if self.lose_confirm:
            await self.wire.close()
            raise ConfirmLost  # before flush can delete the row
        return receipt


async def check_output(conn, responses, results, rows):
    wire = await conn.channel(publisher_confirms=True, on_return_raises=True)
    try:
        await amqp.flush(SPI, Publisher(wire, responses))
    except aiormq.PublishError as exc:
        assert exc.frame.reply_code == 312  # NO_ROUTE
        assert exc.message.body == rows[0].encode()
    else:
        raise AssertionError("missing mandatory return")
    assert pending() == rows

    await wire.queue_bind(results, responses, "results")
    try:
        await amqp.flush(SPI, Publisher(wire, responses, lose_confirm=True))
    except ConfirmLost:
        pass
    else:
        raise AssertionError("missed confirm gap")
    assert pending() == rows

    wire = await conn.channel(publisher_confirms=True, on_return_raises=True)
    publisher = Publisher(wire, responses)
    for _ in rows:
        sent = await amqp.flush(SPI, publisher)
        assert sent
    assert not pending()
    # First command: confirmed before loss, retried, then replayed after ACK loss.
    for raw in [rows[0], *rows]:
        msg = await wire.basic_get(results, no_ack=False)
        assert msg.body == raw.encode()
        props = msg.header.properties
        assert props.delivery_mode == 2 and props.content_type == "application/json"
        assert props.message_id == props.correlation_id == loads(raw)["id"]
        await wire.basic_ack(msg.delivery_tag)


async def smoke():
    prefix = f"smoke.{uuid4().hex}."
    events, responses = prefix + "events", prefix + "responses"
    work, results = prefix + "work", prefix + "results"
    async with aiormq.connect(BROKER) as admin, AsyncExitStack() as cleanup:
        setup = await admin.channel()
        for exchange in (events, responses):
            await setup.exchange_declare(exchange, durable=True)
            cleanup.push_async_callback(setup.exchange_delete, exchange)
        for queue in (work, results):
            await setup.queue_declare(
                queue, durable=True, arguments={"x-expires": 60000}
            )
            cleanup.push_async_callback(setup.queue_delete, queue)
        await setup.queue_bind(work, events, "work")
        # Exercise the actual retry protocol on a private TTL/DLX route.
        retry = prefix + "retry"
        await setup.exchange_declare(retry, durable=True)
        cleanup.push_async_callback(setup.exchange_delete, retry)
        await setup.queue_declare(
            retry,
            durable=True,
            arguments={
                "x-message-ttl": 500,
                "x-dead-letter-exchange": events,
                "x-dead-letter-routing-key": "work",
                "x-expires": 60000,
            },
        )
        cleanup.push_async_callback(setup.queue_delete, retry)
        await setup.queue_bind(retry, retry, "work")
        from unittest.mock import patch

        from socrat_bot.amqp_work import RetryOnBroker

        class Transfer:
            async def basic_publish(self, *args, **kwargs):
                assert kwargs["exchange"] == "retry" and kwargs["mandatory"]
                kwargs["exchange"] = retry
                return await setup.basic_publish(*args, **kwargs)

            async def basic_ack(self, tag):
                await setup.basic_ack(tag)

        deferred = await enqueue(setup, events)
        incoming = await setup.basic_get(work, no_ack=False)
        with patch.object(amqp, "process", side_effect=RetryOnBroker):
            await amqp.handle(SPI, Transfer(), incoming)
        async with asyncio.timeout(5):
            while not (await setup.queue_declare(work, passive=True)).message_count:
                await asyncio.sleep(0.05)
        delayed = await setup.basic_get(work, no_ack=False)
        assert decode(delayed.body, delayed.header.properties) == deferred
        assert delayed.header.properties.headers["x-death"]
        await setup.basic_ack(delayed.delivery_tag)
        async with aiormq.connect(BROKER) as producer:
            wire = await producer.channel(
                publisher_confirms=True, on_return_raises=True
            )
            first = await enqueue(wire, events)
            second = await enqueue(wire, events)
        async with aiormq.connect(BROKER) as responder:
            rows = await check_intake(responder, work, first, second)
            await check_output(responder, responses, results, rows)
        for queue in (work, results):
            state = await setup.queue_declare(queue, passive=True)
            assert state.message_count == state.consumer_count == 0


async def main():
    if not __debug__:
        raise RuntimeError("Run without -O to enable smoke assertions")
    with TemporaryDirectory() as root:
        os.environ["DATABASE_URL"] = f"sqlite:///{root}/smoke.db"
        try:
            Base.metadata.create_all(db.engine())
            with db.session() as tx:
                tx.execute(
                    principal.insert().values(
                        channel=SPI, scopes="cards:read", expires=time.time() + 300
                    )
                )
            async with asyncio.timeout(30):
                await smoke()
        finally:
            db.engine().dispose()
    print(
        "PASS: persistent delivery, prefetch 1, ACK loss/redelivery, mandatory return, confirm loss and duplicate IDs"
    )


if __name__ == "__main__":
    asyncio.run(main())
