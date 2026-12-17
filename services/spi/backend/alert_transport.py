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


def projected_credential(name: str) -> str:
    """Accept one optional line ending without trimming significant spaces."""
    value = (ROOT / name).read_text(encoding="utf-8").removesuffix("\n")
    if not value or "\n" in value:
        msg = "INVALID_RABBITMQ_CREDENTIAL_FILE"
        raise ValueError(msg)
    return value


@contextmanager
def connection() -> Iterator[pika.BlockingConnection]:
    """Reload projected trust and credentials for each bounded handoff."""
    logging.getLogger("pika").setLevel(logging.CRITICAL)
    tls = ssl.create_default_context(cafile=str(ROOT / "ca.crt"))
    credentials = pika.PlainCredentials(
        projected_credential("RABBITMQ_USERNAME"), projected_credential("RABBITMQ_PASSWORD")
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
    """Drain only stale or malformed deliveries; stop at any requeue.

    If admission raises, connection teardown requeues the outstanding delivery
    without risking a second failure masking the original transaction error.
    """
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
                return receipt
            if receipt is not None:
                return receipt
    return None


def dispatch(ticket: str, current: Callable[[str], bool]) -> None:
    """Free superseded work before publication, including under reject-publish pressure.

    Recheck the committed reservation after each get. An intervening publisher
    may own that delivery; in that case release it and abandon this wake.
    """

    def stale(delivery: str) -> tuple[None, bool]:
        """Never remove a current or concurrently superseding ticket."""
        return None, delivery != ticket and current(ticket)

    consume(stale)
    if not current(ticket):
        msg = "DISPATCH_SUPERSEDED"
        raise OSError(msg)
    publish(ticket)
