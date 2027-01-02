"""One TLS connection per enabled vhost; topology belongs to homelab."""

import asyncio
import hashlib
import logging
import os
import random
import re
import ssl
import time
from pathlib import Path

import aiormq
from pamqp.commands import Basic
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from yarl import URL

from .amqp_contract import POLICY, authorize, decode, loads
from .amqp_tables import outbox
from .amqp_work import RetryOnBroker, process, prune, result, stats
from .db import session

ROOT = Path("/run/bot-amqp")


def channels():
    value = os.getenv("BOT_AMQP_CHANNELS", "")
    items = value.split(",") if value else []
    if len(set(items)) != len(items) or set(items) - POLICY.keys():
        raise ValueError("invalid BOT_AMQP_CHANNELS")
    return items


def projection(ch):
    base = ROOT / ch
    # Resolve Kubernetes' atomic symlink once, not once per file.
    root = (
        (base / "..data").resolve(strict=True)
        if (base / "..data").is_symlink()
        else base
    )

    def read(key):
        return (root / ("RABBITMQ_" + key)).read_text().rstrip("\r\n")

    host, user, password = read("HOST"), read("USERNAME"), read("PASSWORD")
    ca = (root / "ca.crt").read_bytes()
    if (
        not re.fullmatch(r"[A-Za-z0-9.-]+", host)
        or not password
        or read("PORT") != "5671"
        or read("VHOST") != ch
        or user != "responder-" + ch
        or hashlib.sha256(ca).hexdigest() != read("CA_SHA256")
    ):
        raise ValueError
    url = URL.build(
        scheme="amqps",
        host=host,
        port=5671,
        user=user,
        password=password,
        path="/" + ch,
        query={"heartbeat": "30"},
    )
    return url, ca


async def flush(ch, wire):
    with session() as db:
        row = db.execute(
            select(outbox).where(outbox.c.channel == ch).order_by(outbox.c.seq).limit(1)
        ).first()
    if not row:
        return False
    data = loads(row.result)
    raw = row.result.encode()
    if data["ok"]:
        if not authorize(ch, data["op"]):
            raw = result(data, 403, "forbidden").encode()
        elif time.time() - row.created > 86400:
            raw = result(data, 410, "result_expired").encode()
    props = Basic.Properties(
        message_id=data["id"],
        correlation_id=data["id"],
        content_type="application/json",
        delivery_mode=2,
    )
    receipt = await wire.basic_publish(
        raw,
        exchange="responses",
        routing_key="results",
        properties=props,
        mandatory=True,
        timeout=10,
    )
    if not isinstance(receipt, Basic.Ack):
        raise RuntimeError  # noqa: TRY004 - negative broker confirmation
    with session() as db:
        db.execute(outbox.delete().where(outbox.c.seq == row.seq))
    return True


async def handle(ch, wire, msg):
    stats[ch, "intake"] += 1
    try:
        command = decode(msg.body, msg.header.properties)
    except (ValueError, RecursionError, OverflowError):
        stats[ch, "poison"] += 1
        await wire.basic_reject(msg.delivery_tag, requeue=False)
        return
    try:
        await process(ch, command)
    except RetryOnBroker:
        # Do not copy x-death, user-id, expiration or arbitrary producer headers.
        receipt = await wire.basic_publish(
            msg.body,
            exchange="retry",
            routing_key="work",
            properties=Basic.Properties(
                message_id=command["id"],
                correlation_id=command["id"],
                content_type="application/json",
                delivery_mode=2,
            ),
            mandatory=True,
            timeout=10,
        )
        if not isinstance(receipt, Basic.Ack):
            raise ConnectionError("Retry transfer unconfirmed")
    await wire.basic_ack(msg.delivery_tag)
    stats[ch, "ack"] += 1


def intake_paused():
    from . import telegram_policy as tg

    with session() as db:
        root = (
            db.scalar(select(tg.limits.c.state).where(tg.limits.c.key == tg.bot_id()))
            or {}
        )
        return tg.pause(root, tg.clock(db)) > 0


async def consume(ch, wire, queue):
    while True:
        msg = await queue.get()
        if ch in ("bot-alerts", "bot-failures") and await asyncio.to_thread(
            intake_paused
        ):
            # Keep long pauses in RabbitMQ rather than exceeding consumer_timeout.
            raise RetryOnBroker
        async with asyncio.timeout(240):
            await handle(ch, wire, msg)


async def run(ch, stop):
    url, ca = projection(ch)
    context = ssl.create_default_context(cadata=ca.decode("ascii"))
    async with asyncio.timeout(12):
        conn = await aiormq.connect(url, context=context)
    workers = []
    slots = 4 if ch in ("bot-alerts", "bot-failures", "bot-spi") else 1
    try:
        queue = asyncio.Queue(maxsize=slots)
        async with asyncio.timeout(12):
            wire = await conn.channel(publisher_confirms=True, on_return_raises=True)
            await wire.basic_qos(prefetch_count=slots)
        stats[ch, "up"] = 1
        check = 0
        while not stop.is_set() and not wire.is_closed:
            for worker in workers:
                if worker.done():
                    await worker
            if time.monotonic() >= check:
                if projection(ch) != (url, ca):
                    return
                check = time.monotonic() + 5
            # Drain committed response events before accepting more work. Startup
            # also covers a crash after ACK but before publishing the response.
            if await flush(ch, wire):
                continue
            if not workers:
                if ch in ("bot-alerts", "bot-failures") and await asyncio.to_thread(
                    intake_paused
                ):
                    await asyncio.sleep(1)
                    continue
                await wire.basic_consume("work", queue.put, no_ack=False)
                workers = [
                    asyncio.create_task(consume(ch, wire, queue)) for _ in range(slots)
                ]
            await asyncio.sleep(0.5)
    finally:
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        stats[ch, "up"] = 0
        async with asyncio.timeout(5):
            await conn.close()


async def supervise(ch, stop):
    delay = 1
    while not stop.is_set():
        start = time.monotonic()
        try:
            await run(ch, stop)
        except Exception:  # noqa: BLE001 - reconnect without logging frames or credentials
            stats[ch, "disconnects"] += 1
        if time.monotonic() - start > 60:
            delay = 1
        try:
            await asyncio.wait_for(stop.wait(), random.uniform(0.5, 1) * delay)
        except TimeoutError:
            pass
        delay = min(delay * 2, 60)


async def maintain(stop):
    while not stop.is_set():
        try:
            await asyncio.to_thread(prune)
        except SQLAlchemyError:
            logging.getLogger(__name__).warning("AMQP retention unavailable")
        try:
            await asyncio.wait_for(stop.wait(), 600)
        except TimeoutError:
            pass


def start():
    enabled = channels()
    stop = asyncio.Event()
    tasks = []
    if enabled:
        # Driver diagnostics can contain connection strings and frames.
        logger = logging.getLogger("aiormq")
        logger.propagate = False
        logger.addHandler(logging.NullHandler())
        tasks = [asyncio.create_task(supervise(ch, stop)) for ch in enabled]
        tasks.append(asyncio.create_task(maintain(stop)))
    return stop, tasks


async def shutdown(group):
    stop, tasks = group
    stop.set()
    if tasks:
        _, pending = await asyncio.wait(tasks, timeout=15)
        for task in pending:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
