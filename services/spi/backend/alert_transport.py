"""One confirmed alert handoff per SPI execution slot, without broker topology rights."""

from __future__ import annotations

import logging
import re
import ssl
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import pika

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

ROOT = Path("/rabbitmq")
HOST = "rabbitmq-common.rabbitmq.svc.cluster.local"
VHOST = "spi-triage"
MAX_DRAIN = 16
TICKET = re.compile(rb"[0-9a-f]{32}:[0-9a-f]{64}")


@contextmanager
def connection() -> Iterator[pika.BlockingConnection]:
    """Reload projected trust and credentials for each bounded handoff."""
    logging.getLogger("pika").setLevel(logging.CRITICAL)
    tls = ssl.create_default_context(cafile=str(ROOT / "ca.crt"))
    credentials = pika.PlainCredentials(
        (ROOT / "RABBITMQ_USERNAME").read_text(), (ROOT / "RABBITMQ_PASSWORD").read_text()
    )
    params = pika.ConnectionParameters(
        host=HOST,
        port=5671,
        virtual_host=VHOST,
        credentials=credentials,
        ssl_options=pika.SSLOptions(tls, HOST),
        socket_timeout=3,
        stack_timeout=5,
        blocked_connection_timeout=5,
        heartbeat=10,
    )
    client = pika.BlockingConnection(params)
    try:
        yield client
    finally:
        if client.is_open:
            client.close()


def publish(ticket: str) -> None:
    """Require a routed, persistent publisher confirmation before waking n8n."""
    body = ticket.encode("ascii")
    if not TICKET.fullmatch(body):
        msg = "INVALID_DISPATCH_TICKET"
        raise ValueError(msg)
    with connection() as client:
        channel = client.channel()
        channel.confirm_delivery()
        channel.basic_publish(
            "events", "work", body, pika.BasicProperties(delivery_mode=2), mandatory=True
        )


def consume(
    admit: Callable[[str], tuple[dict[str, object] | None, bool]],
) -> dict[str, object] | None:
    """Settle after the ownership transaction, never on a webhook response."""
    with connection() as client:
        channel = client.channel()
        for _ in range(MAX_DRAIN):
            method, _, body = channel.basic_get("work", auto_ack=False)
            if method is None:
                break
            if not body or not TICKET.fullmatch(body):
                channel.basic_reject(method.delivery_tag, requeue=False)
                continue
            receipt, settle = admit(body.decode("ascii"))
            if settle:
                channel.basic_ack(method.delivery_tag)
            else:
                channel.basic_reject(method.delivery_tag, requeue=True)
            if receipt is not None:
                return receipt
    return None
