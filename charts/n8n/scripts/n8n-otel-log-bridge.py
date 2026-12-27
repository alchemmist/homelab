"""n8n log-streaming webhook to otel-loki push bridge; stdlib only, no payload logging.

Runs as a sidecar inside the n8n pod. Accepts n8n log-streaming webhook posts on
127.0.0.1:<port>/event, converts each event into one Loki push stream entry, and
forwards it to otel-loki over mTLS using the dedicated n8n client leaf. The SSL
context is rebuilt when the mounted certificate files change (cert-manager leaf
rotation), so no pod reload is required.
"""

import json
import os
import ssl
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Final, override

PORT: Final = int(os.environ.get("BRIDGE_PORT", "9123"))
LOKI_URL: Final = os.environ["LOKI_URL"].rstrip("/")
LOKI_SERVER_NAME: Final = os.environ["LOKI_SERVER_NAME"]
TLS_DIR: Final = os.environ.get("TLS_DIR", "/etc/otel-tls")


class _RotatingContext:
    """Client SSL context cache rebuilt whenever the mounted leaf changes."""

    def __init__(self) -> None:
        """Start with one lock and no context yet."""
        self.lock = threading.Lock()
        self.context: ssl.SSLContext | None = None
        self.stamp: tuple[tuple[int, int] | None, ...] | None = None

    def get(
        self, cert: Path, key: Path, ca: Path, stamp: tuple[tuple[int, int] | None, ...]
    ) -> ssl.SSLContext:
        """Return the verified client context, rebuilding it after leaf rotation."""
        with self.lock:
            if self.context is None or stamp != self.stamp:
                context = ssl.create_default_context(cafile=str(ca))
                context.check_hostname = True
                context.verify_mode = ssl.CERT_REQUIRED
                context.load_cert_chain(str(cert), str(key))
                self.context = context
                self.stamp = stamp
            return self.context


_context = _RotatingContext()


def file_stamp(path: Path) -> tuple[int, int] | None:
    """Return an mtime/size pair, or None while the file is not mounted yet."""
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def ssl_context() -> ssl.SSLContext:
    """Return a verified client SSL context, rebuilding it after leaf rotation."""
    directory = Path(TLS_DIR)
    cert = directory / "tls.crt"
    key = directory / "tls.key"
    ca = directory / "ca.crt"
    stamp: tuple[tuple[int, int] | None, ...] = (
        file_stamp(cert),
        file_stamp(key),
        file_stamp(ca),
    )
    return _context.get(cert, key, ca, stamp)


def push_to_loki(stream_labels: dict[str, str], line: str, timestamp_ns: int) -> None:
    """Push one JSON log line to otel-loki; raise on non-2xx."""
    payload = json.dumps(
        {"streams": [{"stream": stream_labels, "values": [[str(timestamp_ns), line]]}]}
    ).encode()
    request = urllib.request.Request(
        LOKI_URL + "/loki/api/v1/push",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10, context=ssl_context()) as response:
        response.read()


def event_labels(event: object) -> dict[str, str]:
    """Map a n8n log-streaming event to Loki stream labels.

    n8n sends `eventName` and nests `workflowId` inside `payload`; keep the
    event-shaped fallbacks for forwards-compatibility.
    """
    raw = event if isinstance(event, dict) else {}
    raw_payload = raw["payload"] if isinstance(raw.get("payload"), dict) else {}
    workflow_id = str(raw.get("workflowId", raw_payload.get("workflowId", "")))[:64]
    return {
        "job": "n8n",
        "source": "n8n-log-streaming",
        "event": str(raw.get("eventName", raw.get("event", "unknown")))[:64],
        "workflow_id": workflow_id or "none",
    }


class Handler(BaseHTTPRequestHandler):
    """Convert n8n log-streaming events into Loki entries."""

    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:
        """Accept one event post and map it to one Loki push.

        Any failure answers 502 alone: bridge errors never leak payload
        details, n8n only needs the status code.
        """
        if self.path not in ("/event", "/event/"):
            self.send_response(404)
            self.end_headers()
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            event = json.loads(body)
            labels = event_labels(event)
            timestamp_ns = time.time_ns()
            push_to_loki(labels, json.dumps(event, separators=(",", ":")), timestamp_ns)
            self.send_response(200)
        except Exception:
            self.send_response(502)
        self.send_header("Content-Length", "0")
        self.end_headers()

    @override
    def log_message(self, fmt: str, *args: object) -> None:
        """Silence per-request access logs; events may contain workflow context."""


def main() -> None:
    """Serve until stopped."""
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
