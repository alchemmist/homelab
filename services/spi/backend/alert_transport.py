"""One confirmed alert handoff per SPI execution slot, without broker topology rights."""

from __future__ import annotations

import logging
import re
import ssl
import time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, override

import pika

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from pika import _Loop

ROOT = Path("/rabbitmq")
HOST = "rabbitmq-common.rabbitmq.svc.cluster.local"
VHOST = "spi-triage"
MAX_DRAIN = 16
HANDOFF_SECONDS = 10.0
TICKET = re.compile(rb"[0-9a-f]{32}:[0-9a-f]{64}")


def projected_credential(name: str) -> str:
    """Accept one optional line ending without trimming significant spaces."""
    value = (ROOT / name).read_text(encoding="utf-8").removesuffix("\n")
    if not value or "\n" in value:
        msg = "INVALID_RABBITMQ_CREDENTIAL_FILE"
        raise ValueError(msg)
    return value


def timed_adapter(deadline: float) -> type[pika.SelectConnection]:
    """Use Pika 1.3.2's actual polling loop, not deferred blocking callbacks.

    BlockingConnection pumps the adapter timer heap during RPCs, publisher
    confirms and graceful close even when application events are deferred.
    The timer stays armed until the connection loop is disposed.
    """

    class TimedAdapter(pika.SelectConnection):
        """Abort the stream on its owning thread even with heartbeats flowing."""

        def expire(self) -> None:
            """Make the blocking wait observe a transport failure, not a clean close."""
            if not self.is_closed:
                self._terminate_stream(TimeoutError())

        @classmethod
        @override
        def create_connection(
            cls,
            connection_configs: Sequence[pika.ConnectionParameters],
            on_done: Callable[[object], None],
            custom_ioloop: _Loop | None = None,
            workflow: object = None,
        ) -> object:
            """Include resolution and handshake in the same absolute budget."""
            remaining = deadline - time.monotonic()
            if custom_ioloop is None or remaining <= 0:
                raise TimeoutError
            active: TimedAdapter | None = None

            def opened(result: object) -> None:
                """Track the established adapter without replacing Pika's callbacks."""
                nonlocal active
                if isinstance(result, cls):
                    active = result
                on_done(result)

            def abort() -> None:
                """Interrupt connection setup or force the established stream down."""
                if active is None:
                    raise TimeoutError
                active.expire()

            custom_ioloop.call_later(remaining, abort)
            return super().create_connection(connection_configs, opened, custom_ioloop, workflow)

    return TimedAdapter


@contextmanager
def connection(deadline: float | None = None) -> Iterator[pika.BlockingConnection]:
    """Reload projected trust and credentials for each bounded handoff."""
    if deadline is None:
        deadline = time.monotonic() + HANDOFF_SECONDS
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
    client = pika.BlockingConnection(params, _impl_class=timed_adapter(deadline))
    try:
        yield client
    finally:
        if client.is_open:
            client.close()
    if time.monotonic() >= deadline:
        raise TimeoutError


def publish(ticket: str, *, deadline: float | None = None) -> None:
    """Require a routed, persistent publisher confirmation before waking n8n."""
    body = ticket.encode("ascii")
    if not TICKET.fullmatch(body):
        msg = "INVALID_DISPATCH_TICKET"
        raise ValueError(msg)
    with connection(deadline) as client:
        channel = client.channel()
        channel.confirm_delivery()
        channel.basic_publish(
            "events", "work", body, pika.BasicProperties(delivery_mode=2), mandatory=True
        )


def consume(
    admit: Callable[[str], tuple[dict[str, object] | None, bool]],
    *,
    deadline: float | None = None,
) -> dict[str, object] | None:
    """Drain only stale or malformed deliveries; stop at any requeue.

    If admission raises, connection teardown requeues the outstanding delivery
    without risking a second failure masking the original transaction error.
    """
    with connection(deadline) as client:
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

    deadline = time.monotonic() + HANDOFF_SECONDS
    consume(stale, deadline=deadline)
    if not current(ticket):
        msg = "DISPATCH_SUPERSEDED"
        raise OSError(msg)
    publish(ticket, deadline=deadline)
