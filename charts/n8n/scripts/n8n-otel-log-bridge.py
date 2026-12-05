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
from typing import cast, override

PORT = int(os.environ.get("BRIDGE_PORT", "9123"))
LOKI_URL = os.environ["LOKI_URL"].rstrip("/")
LOKI_SERVER_NAME = os.environ["LOKI_SERVER_NAME"]
TLS_DIR = os.environ.get("TLS_DIR", "/etc/otel-tls")

_lock = threading.Lock()
_tls_dir = Path(TLS_DIR)
_tls_state: dict[str, object] = {}


def ssl_context() -> ssl.SSLContext:
    """Return a verified client context, rebuilding it after leaf rotation."""
    cert = _tls_dir / "tls.crt"
    key = _tls_dir / "tls.key"
    ca = _tls_dir / "ca.crt"
    stamp = (file_stamp(cert), file_stamp(key), file_stamp(ca))
    with _lock:
        context = _tls_state.get("context")
        if not isinstance(context, ssl.SSLContext) or _tls_state.get("stamp") != stamp:
            context = ssl.create_default_context(cafile=str(ca))
            context.check_hostname = True
            context.verify_mode = ssl.CERT_REQUIRED
            context.load_cert_chain(str(cert), str(key))
            _tls_state["context"] = context
            _tls_state["stamp"] = stamp
        return context


def file_stamp(path: Path) -> "tuple[int, int] | None":
    """Return an mtime tuple robust to not-yet-mounted files."""
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def push_to_loki(stream_labels: "dict[str, str]", line: str, timestamp_ns: str) -> None:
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


def event_labels(event: "dict[str, object]") -> "dict[str, str]":
    """Map a n8n log-streaming event to Loki stream labels.

    n8n sends `eventName` and nests `workflowId` inside `payload`; keep the
    event-shaped fallbacks for forwards-compatibility.
    """
    raw_payload = event.get("payload")
    payload: dict[str, object] = raw_payload if isinstance(raw_payload, dict) else {}
    return {
        "job": "n8n",
        "source": "n8n-log-streaming",
        "event": str(event.get("eventName", event.get("event", "unknown")))[:64],
        "workflow_id": str(event.get("workflowId", payload.get("workflowId", "")))[:64] or "none",
    }


class Handler(BaseHTTPRequestHandler):
    """Convert n8n log-streaming events into Loki entries."""

    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:
        """Forward one accepted webhook event; never leak payload details."""
        if self.path not in ("/event", "/event/"):
            self.send_response(404)
            self.end_headers()
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            event = cast("dict[str, object]", json.loads(body))
            labels = event_labels(event)
            timestamp_ns = str(time.time_ns())
            push_to_loki(labels, json.dumps(event, separators=(",", ":")), timestamp_ns)
            self.send_response(200)
        except (OSError, ValueError, TypeError):
            # Never leak payload details; n8n only needs the status code.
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
