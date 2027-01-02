"""Private admission and recovery loops. There is deliberately no bot HTTP client."""

import fcntl
import hashlib
import hmac
import http.client
import logging
import os
import random
import signal
import socket
import sqlite3
import ssl
import threading
import time
from collections import Counter
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Protocol, Self, cast, override

from .contract import (
    ALERTS,
    Properties,
    decode,
    digest,
    encode,
    mapping,
    require,
    result,
    submissions,
)
from .ledger import Ledger

HOST = "rabbitmq-common.rabbitmq.svc.cluster.local"
BROKER = Path("/run/rabbitmq")
ACCESS = Path("/run/admission/token")
SPI = Path("/run/spi/token")
MAX_BODY = 512000
MIN_TOKEN = 32
WATCHDOG = 60
INVALID = (KeyError, TypeError, ValueError, RecursionError, OverflowError)


class Delivery(Protocol):
    """Pika delivery tag."""

    delivery_tag: int


class Channel(Protocol):
    """Blocking Pika interface limited to existing routes and queues."""

    is_open: bool
    consumer_tags: list[str]

    def basic_publish(
        self, exchange: str, key: str, body: bytes, *, properties: Properties, mandatory: bool
    ) -> None:
        """Raise on NACK or return."""
        ...

    def basic_consume(self, *, queue: str, on_message_callback: object, auto_ack: bool) -> None:
        """Subscribe to receipts."""
        ...

    def basic_ack(self, tag: int) -> None:
        """Acknowledge one delivery."""
        ...

    def basic_reject(self, tag: int, *, requeue: bool) -> None:
        """Dead-letter one delivery."""
        ...

    def basic_qos(self, *, prefetch_count: int) -> None:
        """Limit outstanding results."""
        ...

    def confirm_delivery(self) -> None:
        """Enable mandatory return handling."""
        ...


class Session(Protocol):
    """Blocking connection with context-managed shutdown."""

    def channel(self) -> Channel:
        """Create a channel without configuring topology."""
        ...

    def process_data_events(self, *, time_limit: float) -> None:
        """Pump heartbeats and callback dispatch."""
        ...

    def __enter__(self) -> Self:
        """Use the open session."""
        ...

    def __exit__(self, *exc: object) -> None:
        """Close even on a failed publish."""
        ...


def token(path: Path) -> str:
    """Never send empty or multiline credentials."""
    value = path.read_text().removesuffix("\n")
    require(len(value) >= MIN_TOKEN and value.isascii() and value.isprintable())
    return value


def connect(driver: ModuleType, lane: str, folder: Path) -> Session:
    """Read a coherent Kubernetes generation; accept only this producer and CA."""

    def read(key: str) -> str:
        return (folder / ("RABBITMQ_" + key)).read_text().removesuffix("\n")

    ca = (folder / "ca.crt").read_bytes()
    require(read("CA_SHA256") == hashlib.sha256(ca).hexdigest())
    require(read("HOST") == HOST and read("PORT") == "5671")
    require(read("USERNAME") == lane and read("VHOST") == lane)
    password = read("PASSWORD")
    require(password and "\n" not in password)
    tls = ssl.create_default_context(cadata=ca.decode("ascii"))
    require(tls.cert_store_stats()["x509_ca"])
    client: Session = driver.BlockingConnection(
        driver.ConnectionParameters(
            host=HOST,
            port=5671,
            virtual_host=lane,
            ssl_options=driver.SSLOptions(tls, HOST),
            credentials=driver.PlainCredentials(lane, password),
            socket_timeout=5,
            stack_timeout=10,
            blocked_connection_timeout=10,
            heartbeat=30,
        )
    )

    return client


def forward(payload: dict[str, object]) -> None:
    """Post the original receipt to SPI without proxy environment or redirects."""
    connection = http.client.HTTPConnection("spi-triage.automation.svc", 8080, timeout=5)
    try:
        connection.request(
            "POST",
            "/telegram-receipt",
            body=encode(payload),
            headers={"Content-Type": "application/json", "X-Worker-Token": token(SPI)},
        )
        response = connection.getresponse()
        require(response.status == HTTPStatus.OK)
        obj = decode(response.read(4096))
        episode = mapping(payload["alert"])["spi_episode"]
        require(
            obj["episode"] == episode
            and obj["event_key"] == digest([episode, mapping(payload["alert"])["status"]])
        )
        pairs = mapping(payload["receipt"]).get("copies", [])
        if not isinstance(pairs, list):
            raise TypeError
        copies = {(c["chat_id"], c["message_id"]) for c in pairs}
        require(
            obj["state"] == ("observed" if copies else "unknown")
            and obj["copies_observed"] == len(copies)
        )
    finally:
        connection.close()


class Runtime:
    """Keep admission, result consumption, SPI and expiration independent on failure."""

    def __init__(self, ledger: Ledger, *, admit: bool) -> None:
        """Keep the startup intake gate independent from draining."""
        self.ledger = ledger
        self.admit = admit
        self.stop = threading.Event()
        self.stats: Counter[str] = Counter(
            dict.fromkeys(
                (
                    "up",
                    "disconnects",
                    "confirmed",
                    "poison",
                    "results",
                    "duplicate",
                    "spi_errors",
                    "intake",
                    "invalid",
                    "unavailable",
                ),
                0,
            )
        )
        self.ticks = {"broker": time.monotonic()}
        if ledger.lane == ALERTS:
            self.ticks["spi"] = time.monotonic()

    def receive(
        self, channel: Channel, delivery: Delivery, properties: Properties, body: bytes
    ) -> None:
        """Reject poison; let storage failures close the connection with unacked work."""
        try:
            fresh = self.ledger.record(result(body, properties))
        except INVALID:
            self.stats["poison"] += 1
            channel.basic_reject(delivery.delivery_tag, requeue=False)
            return
        self.stats["results" if fresh else "duplicate"] += 1
        channel.basic_ack(delivery.delivery_tag)

    def publish(self, driver: ModuleType, channel: Channel) -> bool:
        """Keep even a confirmed publish pending until a terminal receipt."""
        row = self.ledger.next_command()
        if not row:
            return False
        props = driver.BasicProperties(
            content_type="application/json",
            delivery_mode=2,
            message_id=row["id"],
            correlation_id=row["id"],
        )
        channel.basic_publish("events", "work", row["body"], properties=props, mandatory=True)
        self.stats["confirmed"] += 1
        return True

    def broker(self, driver: ModuleType) -> None:
        """One TLS session, two channels; prefetch one. Liveness bounds stuck RPCs."""
        delay = 1
        while not self.stop.is_set():
            self.ticks["broker"] = time.monotonic()
            try:
                folder = (BROKER / "..data").resolve(strict=True)
                with connect(driver, self.ledger.lane, folder) as client:
                    incoming = client.channel()
                    incoming.basic_qos(prefetch_count=1)
                    incoming.basic_consume(
                        queue="results", on_message_callback=self.receive, auto_ack=False
                    )
                    outgoing = client.channel()
                    outgoing.confirm_delivery()
                    self.stats["up"] = 1
                    delay = 1
                    while (
                        not self.stop.is_set()
                        and (BROKER / "..data").resolve(strict=True) == folder
                    ):
                        self.ticks["broker"] = time.monotonic()
                        require(incoming.is_open and incoming.consumer_tags)
                        client.process_data_events(
                            time_limit=0.01 if self.publish(driver, outgoing) else 0.25
                        )
            except (*INVALID, OSError, sqlite3.Error, driver.exceptions.AMQPError):
                self.stats["up"] = 0
                self.stats["disconnects"] += 1
                self.stop.wait(random.SystemRandom().uniform(delay / 2, delay))
                delay = min(delay * 2, 20)
            finally:
                self.stats["up"] = 0

    def spi(self) -> None:
        """No broker acknowledgement depends on SPI availability."""
        while not self.stop.is_set():
            self.ticks["spi"] = time.monotonic()
            try:
                job = self.ledger.next_receipt()
                if job:
                    forward(job[1])
                    self.ledger.forwarded(job[0])
                    continue
            except (*INVALID, OSError, sqlite3.Error, http.client.HTTPException):
                self.stats["spi_errors"] += 1
            self.stop.wait(0.5)

    def accept(self, path: str, raw: bytes) -> int:
        """Admit synchronously; wait for observation only for mutation acknowledgements."""
        if not self.admit or self.stop.is_set():
            return 503
        try:
            items = submissions(self.ledger.lane, path, decode(raw))
            ids = self.ledger.submit(items)
        except INVALID:
            self.stats["invalid"] += 1
            return 400
        self.stats["dropped"] += len(items) - len(ids)
        if path == "/monori" and not ids:
            return 403
        self.stats["intake"] += len(ids)
        if path == "/monori" and items[0].incident.startswith("monori-mutation-"):
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and not self.stop.is_set():
                state, outcome = self.ledger.status(ids[0])
                if state != "pending":
                    return 200 if state == "done" and outcome == "sent" else 409
                self.stop.wait(0.5)
            return 503
        return 202


class Server(ThreadingHTTPServer):
    """Cap concurrent HTTP handlers and suppress exception/payload logging."""

    runtime: Runtime
    slots = threading.BoundedSemaphore(24)

    @override
    def process_request(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: tuple[str, int]
    ) -> None:
        """Cap open sockets and read time."""
        if not isinstance(request, socket.socket):
            raise TypeError
        if self.slots.acquire(blocking=False):
            request.settimeout(8)
            super().process_request(request, client_address)
        else:
            self.shutdown_request(request)

    @override
    def process_request_thread(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: tuple[str, int]
    ) -> None:
        """Return the admission slot on any exit."""
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    @override
    def handle_error(self, _request: object, _client_address: object) -> None:
        """Count disconnected or failed handlers without client details."""
        self.runtime.stats["unavailable"] += 1


class Handler(BaseHTTPRequestHandler):
    """Fixed routes; neither paths nor bodies are logged."""

    @override
    def log_message(self, _format: str, *_args: object) -> None:
        """Suppress the default request and error log."""
        return

    def respond(self, code: int, data: bytes = b"{}", mime: str = "application/json") -> None:
        """Return only fixed status or aggregate data."""
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        """Serve the internal watchdog and aggregate metrics."""
        runtime = cast("Server", self.server).runtime
        if self.path == "/health":
            self.respond(200 if time.monotonic() - min(runtime.ticks.values()) < WATCHDOG else 503)
        elif self.path == "/metrics":
            metrics = {**runtime.stats, **runtime.ledger.gauges()}
            text = "".join(f"bot_publisher_{k} {v}\n" for k, v in metrics.items())
            self.respond(200, text.encode(), "text/plain; version=0.0.4")
        else:
            self.respond(404)

    def do_POST(self) -> None:
        """Authenticate before reading a length-bounded admission request."""
        runtime = cast("Server", self.server).runtime
        try:
            auth = self.headers.get_all("X-Publisher-Token", [])
            if len(auth) != 1 or not hmac.compare_digest(token(ACCESS), auth[0]):
                self.respond(401)
                return
            require(
                self.headers.get_content_type() == "application/json"
                and not self.headers.get_all("Transfer-Encoding")
            )
            lengths = self.headers.get_all("Content-Length", [])
            require(len(lengths) == 1 and 0 < int(lengths[0]) <= MAX_BODY)
            size = int(lengths[0])
            raw = self.rfile.read(size)
            require(len(raw) == size)
            code = runtime.accept(self.path, raw)
        except INVALID:
            code = 400
        except (OSError, sqlite3.Error):
            runtime.stats["unavailable"] += 1
            code = 503
        self.respond(code, b'{"accepted":true}' if code in (200, 202) else b"{}")


def main() -> None:
    """Start the bounded recovery loops under the exclusive ledger lock."""
    pika = import_module("pika")

    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    with Path("/data/publisher.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        runtime = Runtime(
            Ledger(Path("/data/ledger.sqlite"), os.environ["LANE"]),
            admit=os.getenv("ADMIT") == "true",
        )
        token(ACCESS)
        signal.signal(signal.SIGTERM, lambda *_: runtime.stop.set())
        signal.signal(signal.SIGINT, lambda *_: runtime.stop.set())
        with Server(("", 8080), Handler) as server:
            server.runtime = runtime
            threads = [
                threading.Thread(target=runtime.broker, args=(pika,), daemon=True),
                threading.Thread(target=server.serve_forever, daemon=True),
            ]
            if runtime.ledger.lane == ALERTS:
                threads.append(threading.Thread(target=runtime.spi, daemon=True))
            for thread in threads:
                thread.start()
            while not runtime.stop.wait(5):
                runtime.ledger.maintain()
            server.shutdown()
            for thread in threads:
                thread.join(10)


if __name__ == "__main__":
    main()
