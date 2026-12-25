"""Run as a separate container, never in the worker executing repository code."""

from __future__ import annotations

import hmac
import http.client
import json
import logging
import os
import re
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import override

import pika
import psycopg

from .ledger import LIMIT, STAGES, WIKI, ConflictError, Ledger

HOST = "rabbitmq-common.rabbitmq.svc.cluster.local"
ROOT = Path("/rabbitmq")
OK = 200
ERRORS = (
    OSError,
    ValueError,
    psycopg.Error,
    pika.exceptions.AMQPError,
    ConflictError,
    http.client.HTTPException,
)


def connect(tenant: str) -> pika.BlockingConnection:
    """Use a fixed Common destination and projected tenant material only."""
    if tenant not in STAGES:
        raise ValueError
    tls = ssl.create_default_context(cafile=str(ROOT / "ca.crt"))
    user = (ROOT / "RABBITMQ_USERNAME").read_text().removesuffix("\n")
    password = (ROOT / "RABBITMQ_PASSWORD").read_text().removesuffix("\n")
    if not user or not password:
        raise ValueError
    return pika.BlockingConnection(
        pika.ConnectionParameters(
            host=HOST,
            port=5671,
            virtual_host=tenant,
            credentials=pika.PlainCredentials(user, password),
            ssl_options=pika.SSLOptions(tls, HOST),
            socket_timeout=3,
            stack_timeout=5,
            blocked_connection_timeout=5,
            heartbeat=10,
        )
    )


def execute(tenant: str, token: str, stage: str, body: str) -> str:
    """Call the original stage once on loopback; never follow redirects."""
    if stage not in STAGES[tenant]:
        raise ValueError
    timeout = 40 if tenant == WIKI and stage != "close-older" else 850
    conn = http.client.HTTPConnection("127.0.0.1", 8080, timeout=timeout)
    try:
        conn.request(
            "POST",
            "/" + stage,
            body.encode(),
            {"Content-Type": "application/json", "X-Worker-Token": token},
        )
        response = conn.getresponse()
        raw = response.read(LIMIT + 1)
        if response.status != OK or len(raw) > LIMIT or not isinstance(json.loads(raw), list):
            raise ValueError
        return raw.decode()
    finally:
        conn.close()


class Gateway:
    """Serialize effects but admit and deduplicate requests concurrently."""

    def __init__(self, ledger: Ledger, token: str) -> None:
        """Use a dedicated worker secret, never the incoming header as a credential."""
        if not token:
            raise ValueError
        self.db = ledger
        self.token = token
        self.wake = threading.Event()
        self.worker = threading.Thread(target=self.run, daemon=True)

    def ready(self) -> bool:
        """Require both the dispatcher thread and the existing worker listener."""
        if not self.worker.is_alive():
            return False
        conn = http.client.HTTPConnection("127.0.0.1", 8080, timeout=2)
        try:
            conn.request("GET", "/healthz")
            return conn.getresponse().status == OK
        except (OSError, http.client.HTTPException):
            return False
        finally:
            conn.close()

    def step(self) -> bool:
        """Drain stale tickets first and publish only when the work queue is empty."""
        job = None
        key = None
        connection = connect(self.db.tenant)
        try:
            channel = connection.channel()
            method, _, ticket = channel.basic_get("work", auto_ack=False)
            if method is None:
                pending = self.db.pending()
                if pending is None:
                    return False
                channel.confirm_delivery()
                channel.basic_publish(
                    "events",
                    "work",
                    pending.encode(),
                    pika.BasicProperties(delivery_mode=2),
                    mandatory=True,
                )
            elif not ticket or not re.fullmatch(
                rb"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", ticket
            ):
                channel.basic_reject(method.delivery_tag, requeue=False)
            else:
                key = ticket.decode("ascii")
                job = self.db.claim(key)
                channel.basic_ack(method.delivery_tag)
        finally:
            try:
                if connection.is_open:
                    connection.close()
            finally:
                if job is not None and key is not None:
                    try:
                        result = execute(self.db.tenant, self.token, *job)
                    except ERRORS:
                        self.db.finish(key, None)
                        raise
                    else:
                        self.db.finish(key, result)
        return True

    def run(self) -> None:
        """Replay only unclaimed live tickets after a missed wake or broker restart."""
        while True:
            self.wake.clear()
            try:
                if not self.step():
                    self.wake.wait(10)
            except ERRORS as exc:
                logging.getLogger(__name__).warning(
                    "Stage dispatch interrupted: %s", type(exc).__name__
                )
                time.sleep(2)

    def wait(self, stage: str, raw: bytes) -> str:
        """Preserve the n8n array contract; a missing receipt is never success."""
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise TypeError
        key = self.db.submit(stage, payload)
        if key is None:
            return "[]"
        self.wake.set()
        short = self.db.tenant == WIKI and stage != "close-older"
        end = time.monotonic() + (55 if short else 880)
        while time.monotonic() < end:
            result = self.db.receipt(key)
            if result is not None:
                return result
            time.sleep(1)
        raise TimeoutError


def handler(gateway: Gateway) -> type[BaseHTTPRequestHandler]:
    """Expose the same authenticated paths; hide request lines and error bodies."""

    class Handler(BaseHTTPRequestHandler):
        @override
        def log_message(self, *args: object) -> None:
            """Suppress access logging."""

        def do_GET(self) -> None:
            """Check both local processes without consuming any tickets."""
            self.send_response(200 if self.path == "/healthz" and gateway.ready() else 503)
            self.end_headers()

        def do_POST(self) -> None:
            """Never return a job identifier in place of a stage response."""
            self.connection.settimeout(10)
            stage = self.path.removeprefix("/")
            if stage not in STAGES[gateway.db.tenant] or not hmac.compare_digest(
                self.headers.get("X-Worker-Token", "").encode(), gateway.token.encode()
            ):
                self.send_error(403)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= LIMIT:
                    self.send_error(413)
                    return
                raw = self.rfile.read(size)
                if len(raw) != size:
                    self.send_error(400)
                    return
                result = gateway.wait(stage, raw).encode()
            except ConflictError:
                self.send_error(409)
                return
            except (ValueError, TypeError, KeyError):
                self.send_error(422)
                return
            except (OSError, psycopg.Error):
                self.send_error(503)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(result)))
            self.end_headers()
            self.wfile.write(result)

    return Handler


if __name__ == "__main__":
    logging.getLogger("pika").setLevel(logging.CRITICAL)
    gateway = Gateway(
        Ledger(os.environ["DATABASE_URL"], os.environ["TENANT"]), os.environ["WORKER_TOKEN"]
    )
    with ThreadingHTTPServer((os.environ["LISTEN_BIND"], 8081), handler(gateway)) as server:
        gateway.worker.start()
        server.serve_forever()
