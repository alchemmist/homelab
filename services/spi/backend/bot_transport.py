"""One bounded, mandatory-confirmed bot-spi handoff; operator owns all topology."""

from __future__ import annotations

import hashlib
import logging
import ssl
import time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import pika

if TYPE_CHECKING:
    from collections.abc import Iterator

    from services.spi.backend.alert_transport import HANDOFF_SECONDS, HOST, MAX_DRAIN, timed_adapter
    from services.spi.backend.bot_commands import Commands
else:
    from alert_transport import HANDOFF_SECONDS, HOST, MAX_DRAIN, timed_adapter

ROOT = Path("/run/bot-amqp/bot-spi")
CHANNEL = "bot-spi"
JSON = "application/json"
PERSISTENT = 2


def parameters() -> pika.ConnectionParameters:
    """Use exactly one projected generation; never load the credential-bearing URL."""
    generation = (ROOT / "..data").resolve(strict=True)
    ca = (generation / "ca.crt").read_bytes()
    expected = {
        "HOST": HOST,
        "PORT": "5671",
        "USERNAME": CHANNEL,
        "VHOST": CHANNEL,
        "CA_SHA256": hashlib.sha256(ca).hexdigest(),
    }
    for key, value in expected.items():
        if (generation / ("RABBITMQ_" + key)).read_bytes() != value.encode():
            msg = "INVALID_BOT_PROJECTION"
            raise ValueError(msg)
    password = (generation / "RABBITMQ_PASSWORD").read_text(encoding="utf-8")
    if not ca or not password or "\n" in password:
        raise ValueError
    tls = ssl.create_default_context(cadata=ca.decode("ascii"))
    return pika.ConnectionParameters(
        host=HOST,
        port=5671,
        virtual_host=CHANNEL,
        credentials=pika.PlainCredentials(CHANNEL, password),
        ssl_options=pika.SSLOptions(tls, HOST),
        socket_timeout=3,
        stack_timeout=5,
        blocked_connection_timeout=5,
        heartbeat=30,
    )


@contextmanager
def connection() -> Iterator[pika.BlockingConnection]:
    """Bound RPCs, confirms and close with the same Pika timer as SPI dispatch."""
    logging.getLogger("pika").setLevel(logging.CRITICAL)
    deadline = time.monotonic() + HANDOFF_SECONDS
    client = pika.BlockingConnection(parameters(), _impl_class=timed_adapter(deadline))
    try:
        yield client
    finally:
        if client.is_open:
            client.close()


def tick(commands: Commands, mode: str) -> None:
    """Process replies before reservations; connection loss requeues any uncommitted get."""
    commands.sweep()
    with connection() as client:
        channel = client.channel()
        for _ in range(MAX_DRAIN):
            method, props, body = channel.basic_get("results", auto_ack=False)
            if method is None:
                break
            if (
                props is not None
                and props.content_type == JSON
                and props.delivery_mode == PERSISTENT
                and props.reply_to is None
                and isinstance(props.message_id, str)
                and props.correlation_id == props.message_id
                and body
                and commands.accept(props.message_id, body)
            ):
                channel.basic_ack(method.delivery_tag)
            else:
                channel.basic_reject(method.delivery_tag, requeue=False)
        attempt = commands.prepare(mode)
        if attempt:
            identifier, request = attempt
            channel.confirm_delivery()
            channel.basic_publish(
                "events",
                "work",
                request,
                pika.BasicProperties(
                    content_type=JSON,
                    delivery_mode=PERSISTENT,
                    message_id=identifier,
                    correlation_id=identifier,
                ),
                mandatory=True,
            )
