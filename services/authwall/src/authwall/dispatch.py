"""One serial derivative dispatcher. Only an opaque wallpaper ID crosses Common."""

from __future__ import annotations

import logging
import re
import ssl
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING

import pika
import psycopg

if TYPE_CHECKING:
    from collections.abc import Callable

    from authwall.db import PostgresDB

ROOT = Path("/rabbitmq")
HOST = "rabbitmq-common.rabbitmq.svc.cluster.local"
TICKET = re.compile(rb"[0-9a-f]{32}")
LOGGER = logging.getLogger(__name__)


def _credential(name: str) -> str:
    value = (ROOT / name).read_text(encoding="utf-8").removesuffix("\n")
    if not value or "\n" in value:
        msg = "Invalid projected credential"
        raise ValueError(msg)
    return value


def connect() -> pika.BlockingConnection:
    """Reload projected credentials and CA without taking a URL from a request."""
    logging.getLogger("pika").setLevel(logging.CRITICAL)
    tls = ssl.create_default_context(cafile=str(ROOT / "ca.crt"))
    return pika.BlockingConnection(
        pika.ConnectionParameters(
            host=HOST,
            port=5671,
            virtual_host="authwall",
            credentials=pika.PlainCredentials(
                _credential("RABBITMQ_USERNAME"), _credential("RABBITMQ_PASSWORD")
            ),
            ssl_options=pika.SSLOptions(tls, HOST),
            socket_timeout=3,
            stack_timeout=5,
            blocked_connection_timeout=5,
            heartbeat=10,
        )
    )


class Dispatcher:
    """Reconstruct lost tickets from queued rows; never retry a claimed webhook."""

    def __init__(self, db: PostgresDB, process: Callable[[str], None]) -> None:
        """Keep the wakeup advisory; the durable row survives restart."""
        self.db = db
        self.process = process
        self.wake = Event()

    def step(self) -> bool:
        """Drain before publishing so a full queue cannot block recovery."""
        claimed: str | None = None
        client = connect()
        try:
            channel = client.channel()
            method, _, body = channel.basic_get("work", auto_ack=False)
            if method is None:
                pending = self.db.next_ticket()
                if pending is None:
                    return False
                ticket = pending.encode("ascii")
                if not TICKET.fullmatch(ticket):
                    msg = "Invalid pending wallpaper identifier"
                    raise ValueError(msg)
                channel.confirm_delivery()
                channel.basic_publish(
                    "events", "work", ticket, pika.BasicProperties(delivery_mode=2), mandatory=True
                )
            elif not body or not TICKET.fullmatch(body):
                channel.basic_reject(method.delivery_tag, requeue=False)
            else:
                candidate = body.decode("ascii")
                if self.db.claim_ticket(candidate):
                    claimed = candidate
                channel.basic_ack(method.delivery_tag)
        finally:
            try:
                if client.is_open:
                    client.close()
            finally:
                if claimed is not None:
                    self.process(claimed)
        return True

    def run(self) -> None:
        """Back off on transport failure and periodically recover missed wakeups."""
        delay = 1
        while True:
            self.wake.clear()
            try:
                more = self.step()
            except (OSError, ValueError, pika.exceptions.AMQPError, psycopg.Error) as exc:
                LOGGER.warning(
                    "Derivative dispatch unavailable (%s); inspect broker and outstanding rows",
                    type(exc).__name__,
                )
                Event().wait(delay)
                delay = min(delay * 2, 60)
            else:
                delay = 1
                if not more:
                    self.wake.wait(60)
