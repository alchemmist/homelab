"""Expose bounded management statistics and a confirmed AMQPS round trip."""

import base64
import json
import logging
import os
import ssl
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

import pika

logging.disable(logging.CRITICAL)
host = os.environ["HOST"]
tier = os.environ["TIER"]
probe = Path("/probe")
monitor = Path("/monitor")


def collect():
    """Use a monitoring-only identity; never expose response bodies or headers."""
    context = ssl.create_default_context(cafile="/probe/ca.crt")
    auth = ":".join((monitor / k).read_text() for k in ("username", "password"))
    token = base64.b64encode(auth.encode()).decode()

    def fetch(endpoint):
        request = Request(
            f"https://{host}:15671/api/{endpoint}",
            headers={"Authorization": "Basic " + token},
        )
        with urlopen(request, context=context, timeout=3) as response:
            return json.load(response)

    nodes = fetch("nodes")
    yield "nodes " + str(sum(bool(n["running"]) for n in nodes))
    for key in ("mem_alarm", "disk_free_alarm", "partitions"):
        yield f"{key} {int(any(n.get(key) for n in nodes))}"
    for key in ("mem_used", "disk_free"):
        for n in nodes:
            if key in n:
                yield f"{key}{{broker={json.dumps(n['name'])}}} {n[key]}"
    queues = fetch("queues")
    seen = set()
    for queue in queues:
        if queue["name"] not in ("work", "dead"):
            continue
        vhost = queue["vhost"]
        labels = f"vhost={json.dumps(vhost)},queue={json.dumps(queue['name'])}"
        seen.add((vhost, queue["name"]))
        for key in ("consumers", "messages_ready", "messages_unacknowledged"):
            if key in queue:
                yield f"{key}{{{labels}}} {queue[key]}"
        for key in ("publish", "deliver_get", "ack", "redeliver"):
            value = queue.get("message_stats", {}).get(key, 0)
            yield f"{key}_total{{{labels}}} {value}"
        if tier == "critical":
            available = queue["type"] == "quorum" and len(queue.get("online", [])) >= 2
            yield f"quorum{{{labels}}} {int(available)}"
    expected = {
        (v, q) for v in os.environ["VHOSTS"].split(",") for q in ("work", "dead")
    }
    yield "missing_queues " + str(len(expected - seen))


def roundtrip():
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
        nonce = uuid.uuid4().bytes
        channel.basic_publish(
            "events",
            "work",
            nonce,
            pika.BasicProperties(delivery_mode=2),
            mandatory=True,
        )
        for _ in range(10):
            method, _, body = channel.basic_get("work", auto_ack=False)
            if not method:
                time.sleep(0.1)
                continue
            channel.basic_ack(method.delivery_tag)
            if body == nonce:
                return 1
        return 0
    finally:
        if connection.is_open:
            connection.close()


class Handler(BaseHTTPRequestHandler):
    """Serve the last observation without making a scrape trigger a publish."""

    def do_GET(self):
        if self.path != "/metrics":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        return


server = HTTPServer(("", 9108), Handler)
server.timeout = 1
while True:
    try:
        lines = list(collect()) + ["management_up 1"]
    except Exception:
        lines = ["management_up 0"]
    try:
        success = roundtrip()
    except Exception:
        success = 0
    lines.extend([f"canary {success}", f"observed_seconds {int(time.time())}"])
    payload = "".join(f"socrat_rabbitmq_{line}\n" for line in lines).encode()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        server.handle_request()
