"""Expose bounded management statistics and a confirmed AMQPS round trip."""

import base64
import json
import logging
import multiprocessing
import os
import ssl
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from typing import TYPE_CHECKING, ClassVar, override
from urllib.request import Request, urlopen

import pika

if TYPE_CHECKING:
    from collections.abc import Iterator

MAJORITY = 2
logging.disable(logging.CRITICAL)
host = os.environ["HOST"]
tier = os.environ["TIER"]
probe = Path("/probe")
monitor = Path("/monitor")


def collect() -> "Iterator[str]":
    """Use a monitoring-only identity; never expose response bodies or headers."""
    context = ssl.create_default_context(cafile="/probe/ca.crt")
    auth = ":".join((monitor / k).read_text() for k in ("username", "password"))
    token = base64.b64encode(auth.encode()).decode()

    def fetch(endpoint: str) -> list[dict[str, object]]:
        request = Request(
            f"https://{host}:15671/api/{endpoint}",
            headers={"Authorization": "Basic " + token},
        )
        with urlopen(request, context=context, timeout=3) as response:
            result = json.load(response)
            if not isinstance(result, list) or not all(isinstance(row, dict) for row in result):
                reason = "Unexpected management API response"
                raise ValueError(reason)
            return result

    nodes = fetch("nodes")
    yield "nodes " + str(sum(bool(n["running"]) for n in nodes))
    for key in ("mem_alarm", "disk_free_alarm", "partitions"):
        yield f"{key} {int(any(n.get(key) for n in nodes))}"
    for key in ("mem_used", "disk_free"):
        for n in nodes:
            if key in n:
                yield f"{key}{{broker={json.dumps(n['name'])}}} {n[key]}"
    queues = fetch("queues")
    seen: set[tuple[str, str]] = set()
    for queue in queues:
        if queue["name"] not in ("work", "dead", "results"):
            continue
        vhost = queue["vhost"]
        if not isinstance(vhost, str) or not isinstance(queue["name"], str):
            continue
        labels = f"vhost={json.dumps(vhost)},queue={json.dumps(queue['name'])}"
        seen.add((vhost, queue["name"]))
        for key in ("consumers", "messages_ready", "messages_unacknowledged"):
            if key in queue:
                yield f"{key}{{{labels}}} {queue[key]}"
        for key in ("publish", "deliver_get", "ack", "redeliver"):
            stats = queue.get("message_stats")
            value = stats.get(key, 0) if isinstance(stats, dict) else 0
            yield f"{key}_total{{{labels}}} {value}"
        if tier == "critical":
            online = queue.get("online")
            available = (
                queue["type"] == "quorum" and isinstance(online, list) and len(online) >= MAJORITY
            )
            yield f"quorum{{{labels}}} {int(available)}"
    expected = {(v, q) for v in os.environ["VHOSTS"].split(",") for q in ("work", "dead")}
    expected.update((v, "results") for v in os.getenv("BOT_CHANNELS", "").split(",") if v)
    yield "missing_queues " + str(len(expected - seen))


def roundtrip() -> int:
    """Consume only the synthetic vhost and verify the exact published nonce."""
    ctx = ssl.create_default_context(cafile="/probe/ca.crt")
    params = pika.URLParameters((probe / "RABBITMQ_URL").read_text())
    params.ssl_options = pika.SSLOptions(ctx, host)
    params.stack_timeout = 4
    params.socket_timeout = 2
    params.blocked_connection_timeout = 3
    connection = pika.BlockingConnection(params)
    try:
        channel = connection.channel()
        channel.confirm_delivery()
        deadline = time.monotonic() + 3
        stale = False
        while time.monotonic() < deadline:
            previous, _, _ = channel.basic_get("work", auto_ack=False)
            if not previous:
                break
            channel.basic_reject(previous.delivery_tag, requeue=False)
            stale = True
        else:
            return 0
        if stale:
            return 0
        nonce = uuid.uuid4().bytes
        channel.basic_publish(
            "events",
            "work",
            nonce,
            pika.BasicProperties(delivery_mode=2),
            mandatory=True,
        )
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            method, _, body = channel.basic_get("work", auto_ack=False)
            if not method:
                time.sleep(0.1)
                continue
            if body != nonce:
                channel.basic_reject(method.delivery_tag, requeue=False)
                return 0
            channel.basic_ack(method.delivery_tag)
            return 1
        return 0
    finally:
        if connection.is_open:
            connection.close()


class Handler(BaseHTTPRequestHandler):
    """Serve the last observation without making a scrape trigger a publish."""

    timeout: ClassVar[float | None] = 5

    def do_GET(self) -> None:
        """Serve Prometheus exposition only at the metrics endpoint."""
        if self.path != "/metrics":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.end_headers()
        self.wfile.write(payload)

    @override
    def log_message(self, format: str, *args: object) -> None:
        """Do not log request data."""
        del format, args


def probe_once() -> None:
    """Signal success only after the broker connection has closed cleanly."""
    try:
        success = roundtrip()
    except Exception:
        success = 0
    raise SystemExit(0 if success else 1)


def bounded_probe() -> int:
    """Enforce a wall-clock deadline even during confirm and close waits."""
    worker = multiprocessing.get_context("spawn").Process(target=probe_once)
    worker.start()
    worker.join(timeout=12)
    if worker.is_alive():
        worker.kill()
        worker.join(timeout=1)
        return 0
    return int(worker.exitcode == 0)


if __name__ == "__main__":
    server = HTTPServer(("", 9108), Handler)
    payload = b""
    Thread(target=server.serve_forever, daemon=True).start()
    while True:
        try:
            lines = [*collect(), "management_up 1"]
        except Exception:
            lines = ["management_up 0"]
        try:
            success = bounded_probe()
        except Exception:
            success = 0
        lines.extend([f"canary {success}", f"observed_seconds {int(time.time())}"])
        payload = "".join(f"socrat_rabbitmq_{line}\n" for line in lines).encode()
        time.sleep(30)
