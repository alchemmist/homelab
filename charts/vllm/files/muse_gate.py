"""Share one Muse context pool across small parallel and exclusive requests."""

import hmac
import json
import os
import select
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException, HTTPResponse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast, override

VLLM = os.environ.get("MUSE_ENGINE") == "vllm"
SLOTS = 3
OUTPUT_LIMIT = 8192
PROMPT_LIMIT = 32768
BODY_LIMIT = 16777216


class MuseServer(ThreadingHTTPServer):
    """Store the expected bearer header for request handlers."""

    authorization: bytes


class Admission:
    """Admit batches of up to three jobs, draining them before an exclusive turn."""

    def __init__(self) -> None:
        """Start with an empty admission queue."""
        self.changed = threading.Condition()
        self.queue: list[object] = []
        self.used = 0

    @contextmanager
    def acquire(
        self, disconnected: Callable[[], bool], *, auto: bool, timeout: float = 6900
    ) -> Iterator[None]:
        """Reserve capacity until the last byte, including streamed completions."""
        cost = 1 if auto else SLOTS
        ticket = object()
        deadline = time.monotonic() + timeout
        with self.changed:
            self.queue.append(ticket)
            self.changed.notify_all()
            try:
                while self.queue[0] is not ticket or self.used + cost > SLOTS:
                    if disconnected():
                        raise ConnectionAbortedError
                    if time.monotonic() >= deadline:
                        raise TimeoutError
                    self.changed.wait(1)
                self.used += cost
            finally:
                self.queue.remove(ticket)
                self.changed.notify_all()
        try:
            yield
        finally:
            with self.changed:
                self.used -= cost
                self.changed.notify_all()


admission = Admission()
capacity = threading.BoundedSemaphore(12)


class Handler(BaseHTTPRequestHandler):
    """Keep the authenticated upstream private and forward SSE without buffering."""

    @override
    def log_message(self, *args: object) -> None:
        """Never record request data or credentials."""

    def reply(self, status: int, message: str) -> None:
        """Send a JSON error response."""
        body = json.dumps({"error": {"message": message, "type": "muse_gateway"}}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def disconnected(self) -> bool:
        """Check for a closed client socket without consuming input."""
        return bool(select.select([self.connection], [], [], 0)[0]) and not self.connection.recv(
            1, socket.MSG_PEEK
        )

    @contextmanager
    def upstream(
        self, path: str, payload: dict[str, object] | None = None
    ) -> Iterator[HTTPResponse]:
        """Close the upstream connection after each response."""
        conn = HTTPConnection("127.0.0.1", 8001, timeout=7200)
        try:
            conn.request(
                "POST" if payload is not None else "GET",
                path,
                None if payload is None else json.dumps(payload, ensure_ascii=False).encode(),
                {
                    "Authorization": self.headers["Authorization"],
                    "Content-Type": "application/json",
                },
            )
            yield conn.getresponse()
        finally:
            conn.close()

    def budget(self, data: dict[str, object], *, auto: bool) -> None:
        """Count the actual model template for automation, including tools."""
        if data.get("n", 1) != 1:
            msg = "Only one completion per request is supported"
            raise ValueError(msg)
        if not auto:
            return
        messages = data.get("messages")
        if self.path != "/v1/chat/completions" or not isinstance(messages, list):
            msg = "Use chat completions for muse-auto"
            raise ValueError(msg)
        for message in messages:
            if not isinstance(message, dict):
                msg = "Invalid message"
                raise TypeError(msg)
            content = message.get("content")
            if isinstance(content, list) and any(
                not isinstance(p, dict) or p.get("type") != "text" for p in content
            ):
                msg = "Use muse-turbo for multimodal input"
                raise ValueError(msg)
        limit = data.pop("max_completion_tokens", data.get("max_tokens", OUTPUT_LIMIT))
        if type(limit) is not int or not 1 <= limit <= OUTPUT_LIMIT:
            msg = "muse-auto allows 1 to 8192 output tokens"
            raise ValueError(msg)
        data.pop("n_predict", None)
        data["max_tokens"] = limit
        if VLLM:
            with self.upstream("/tokenize", data) as response:
                if response.status != HTTPStatus.OK or not (
                    0 < json.load(response)["count"] <= PROMPT_LIMIT
                ):
                    msg = "muse-auto allows 32768 prompt tokens including template and tools"
                    raise ValueError(msg)
            return
        with self.upstream("/apply-template", data) as response:
            if response.status != HTTPStatus.OK:
                msg = "Invalid chat template input"
                raise ValueError(msg)
            prompt = json.load(response)["prompt"]
        with self.upstream(
            "/tokenize", {"content": prompt, "add_special": True, "parse_special": True}
        ) as response:
            if (
                response.status != HTTPStatus.OK
                or len(json.load(response)["tokens"]) > PROMPT_LIMIT
            ):
                msg = "muse-auto allows 32768 prompt tokens including template and tools"
                raise ValueError(msg)

    def forward(self, payload: dict[str, object] | None = None) -> None:
        """Stream the response and include locally queued requests in metrics."""
        with self.upstream(self.path, payload) as response:
            self.send_response(response.status)
            self.send_header("Content-Type", response.getheader("Content-Type", "application/json"))
            self.send_header("Connection", "close")
            self.end_headers()
            self.started = True
            if self.path == "/metrics" and response.status == HTTPStatus.OK:
                for raw_line in response:
                    line = raw_line
                    if line.startswith(b"llamacpp:requests_deferred "):
                        waiting = int(float(line.split()[1])) + len(admission.queue)
                        line = f"llamacpp:requests_deferred {waiting}\n".encode()
                    elif line.startswith(b"vllm:num_requests_waiting{"):
                        labels, _, value = line.rpartition(b" ")
                        waiting = int(float(value)) + len(admission.queue)
                        line = labels + f" {waiting}\n".encode()
                    self.wfile.write(line)
                return
            while chunk := response.read1(65536):
                self.wfile.write(chunk)

    def handle_api(self) -> None:
        """Authenticate and dispatch a bounded request."""
        self.started = False
        self.connection.settimeout(60)
        if not hmac.compare_digest(
            self.headers.get("Authorization", "").encode(),
            cast("MuseServer", self.server).authorization,
        ):
            return self.reply(401, "Unauthorized")
        if VLLM and self.path not in {
            "/v1/chat/completions",
            "/v1/completions",
            "/metrics",
            "/v1/models",
            "/health",
        }:
            return self.reply(404, "Unknown endpoint")
        if self.command == "GET":
            return self.forward()
        return self.handle_completion()

    def handle_completion(self) -> None:
        """Validate and forward a completion while holding a queue slot."""
        if not capacity.acquire(blocking=False):
            return self.reply(429, "Muse queue full")
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if self.headers.get("Transfer-Encoding") or not 0 < size <= BODY_LIMIT:
                return self.reply(413, "Expected a JSON body up to 16 MiB")
            raw = self.rfile.read(size)
            data = json.loads(raw)
            del raw
            if not isinstance(data, dict):
                return self.reply(400, "Expected a JSON object")
            if VLLM:
                for message in data.get("messages", []):
                    parts = message.get("content") if isinstance(message, dict) else None
                    if isinstance(parts, list) and any(
                        not isinstance(part, dict) or part.get("type") != "text" for part in parts
                    ):
                        return self.reply(400, "Muse INT4 accepts text only")
                data.pop("chat_template", None)
                data.pop("chat_template_kwargs", None)
                data.pop("kv_transfer_params", None)
            auto = data.get("model") == "muse-auto"
            data["model"] = "muse-glimmer-1.5-30b"
            with admission.acquire(self.disconnected, auto=auto):
                self.budget(data, auto=auto)
                self.forward(data)
        finally:
            capacity.release()

    def do_POST(self) -> None:
        """Map request and upstream failures to HTTP errors."""
        try:
            self.handle_api()
        except (ValueError, KeyError, TypeError):
            if not self.started:
                self.reply(400, "Invalid request or profile token budget exceeded")
        except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
            return
        except (OSError, HTTPException):
            if not self.started:
                self.reply(503, "Muse unavailable")

    def do_GET(self) -> None:
        """Use the same authentication and error handling as POST."""
        self.do_POST()


if __name__ == "__main__":
    server = MuseServer(("0.0.0.0", 8000), Handler)
    server.authorization = b"Bearer " + Path("/auth/api-key").read_bytes().strip()
    server.serve_forever()
