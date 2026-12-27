"""Share one Muse context pool across small parallel and exclusive requests."""

import hmac
import json
import select
import socket
import threading
import time
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class Admission:
    """Admit batches of up to three jobs, draining them before an exclusive turn."""

    def __init__(self):
        self.changed = threading.Condition()
        self.queue = []
        self.used = 0

    @contextmanager
    def acquire(self, auto, disconnected, timeout=6900):
        """Reserve capacity until the last byte, including streamed completions."""
        cost = 1 if auto else 3
        ticket = object()
        deadline = time.monotonic() + timeout
        with self.changed:
            self.queue.append(ticket)
            self.changed.notify_all()
            try:
                while self.queue[0] is not ticket or self.used + cost > 3:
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

    def log_message(self, *args):
        """Never record request data or credentials."""

    def reply(self, status, message):
        body = json.dumps(
            {"error": {"message": message, "type": "muse_gateway"}}
        ).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def disconnected(self):
        return bool(
            select.select([self.connection], [], [], 0)[0]
        ) and not self.connection.recv(1, socket.MSG_PEEK)

    @contextmanager
    def upstream(self, path, payload=None):
        conn = HTTPConnection("127.0.0.1", 8001, timeout=7200)
        try:
            conn.request(
                "POST" if payload is not None else "GET",
                path,
                None
                if payload is None
                else json.dumps(payload, ensure_ascii=False).encode(),
                {
                    "Authorization": self.headers["Authorization"],
                    "Content-Type": "application/json",
                },
            )
            yield conn.getresponse()
        finally:
            conn.close()

    def budget(self, data, auto):
        """Count the actual model template for automation, including tools."""
        if data.get("n", 1) != 1:
            raise ValueError("Only one completion per request is supported")
        if not auto:
            return
        if self.path != "/v1/chat/completions" or not isinstance(
            data.get("messages"), list
        ):
            raise ValueError("Use chat completions for muse-auto")
        for message in data["messages"]:
            if not isinstance(message, dict):
                raise TypeError("Invalid message")
            content = message.get("content")
            if isinstance(content, list) and any(
                not isinstance(p, dict) or p.get("type") != "text" for p in content
            ):
                raise ValueError("Use muse-turbo for multimodal input")
        limit = data.pop("max_completion_tokens", data.get("max_tokens", 8192))
        if type(limit) is not int or not 1 <= limit <= 8192:
            raise ValueError("muse-auto allows 1 to 8192 output tokens")
        data.pop("n_predict", None)
        data["max_tokens"] = limit
        with self.upstream("/apply-template", data) as response:
            if response.status != 200:
                raise ValueError("Invalid chat template input")
            prompt = json.load(response)["prompt"]
        with self.upstream(
            "/tokenize", {"content": prompt, "add_special": True, "parse_special": True}
        ) as response:
            if response.status != 200 or len(json.load(response)["tokens"]) > 32768:
                raise ValueError(
                    "muse-auto allows 32768 prompt tokens including template and tools"
                )

    def forward(self, payload=None):
        with self.upstream(self.path, payload) as response:
            self.send_response(response.status)
            self.send_header(
                "Content-Type", response.getheader("Content-Type", "application/json")
            )
            self.send_header("Connection", "close")
            self.end_headers()
            self.started = True
            if self.path == "/metrics" and response.status == 200:
                for line in response:
                    if line.startswith(b"llamacpp:requests_deferred "):
                        waiting = int(float(line.split()[1])) + len(admission.queue)
                        line = f"llamacpp:requests_deferred {waiting}\n".encode()
                    self.wfile.write(line)
                return
            while chunk := response.read1(65536):
                self.wfile.write(chunk)

    def handle_api(self):
        self.started = False
        self.connection.settimeout(60)
        if not hmac.compare_digest(
            self.headers.get("Authorization", "").encode(), self.server.authorization
        ):
            return self.reply(401, "Unauthorized")
        if self.command == "GET":
            return self.forward()
        if not capacity.acquire(False):
            return self.reply(429, "Muse queue full")
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if self.headers.get("Transfer-Encoding") or not 0 < size <= 16777216:
                return self.reply(413, "Expected a JSON body up to 16 MiB")
            raw = self.rfile.read(size)
            data = json.loads(raw)
            del raw
            if not isinstance(data, dict):
                return self.reply(400, "Expected a JSON object")
            auto = data.get("model") == "muse-auto"
            data["model"] = "muse-glimmer-1.5-30b"
            with admission.acquire(auto, self.disconnected):
                self.budget(data, auto)
                self.forward(data)
        finally:
            capacity.release()

    def do_POST(self):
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

    do_GET = do_POST


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", 8000), Handler)
    server.authorization = b"Bearer " + Path("/auth/api-key").read_bytes().strip()
    server.serve_forever()
