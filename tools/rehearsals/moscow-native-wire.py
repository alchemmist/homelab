#!/usr/bin/env python3
"""Private namespace fixture: exercise the native eight-socket owner and tunnel."""

import contextlib
import hashlib
import http.server
import json
import secrets
import socket
import ssl
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, override

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from contextlib import AbstractContextManager

RESPONSE_LIMIT = 8192


@contextlib.contextmanager
def running(cfg: "dict[str, object]", name: str) -> "Iterator[subprocess.Popen[bytes]]":
    """Run lab-xray with the staged JSON config file until the block exits."""
    p = Path("/run") / (name + ".json")
    p.write_text(json.dumps(cfg))
    p.chmod(0o600)
    proc = subprocess.Popen(
        ["/usr/local/bin/lab-xray", "run", "-config", str(p)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        yield proc
    finally:
        proc.terminate()
        proc.wait(timeout=5)
        p.unlink()


def verify(
    public: str,
    entries: "list[tuple[str, int, str]]",
    exclusive: "Callable[[Path, tuple[object, ...]], AbstractContextManager[None]]",
    lock: Path,
    identity: "tuple[object, ...]",
    wg_probe: "Callable[[], object]",
    acquire_return: "Callable[[], object]",
) -> None:
    """Verify the native wire through the pinned sockets.

    The TLS client is a minimal synthetic Trojan CONNECT with a
    strict private CA and SAN check.
    """
    if (
        socket.gethostname() != "lima-ingress-cni-evening"
        or Path("/proc/self/ns/net").samefile("/proc/1/ns/net")
        or Path("/proc/self/ns/mnt").samefile("/proc/1/ns/mnt")
    ):
        msg = "private disposable namespaces required"
        raise RuntimeError(msg)
    if (lock.parent / "direct").exists():
        msg = "direct admission not fenced"
        raise RuntimeError(msg)
    key = secrets.token_urlsafe(32)
    marker = secrets.token_hex(16).encode()
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost",
            "-keyout",
            "/run/tls.key",
            "-out",
            "/run/tls.crt",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    inbounds: list[object] = []
    server: dict[str, object] = {"inbounds": inbounds, "outbounds": [{"protocol": "freedom"}]}
    for name, port, proto in entries:
        if name == "websecure":
            continue
        inbound = {"listen": public, "port": port}
        if name == "sharedweb":
            inbound.update(
                protocol="trojan",
                settings={"clients": [{"password": key}]},
                streamSettings={
                    "security": "tls",
                    "tlsSettings": {
                        "certificates": [
                            {
                                "certificateFile": "/run/tls.crt",
                                "keyFile": "/run/tls.key",
                            }
                        ]
                    },
                },
            )
        else:
            inbound.update(
                protocol="dokodemo-door",
                settings={
                    "address": public if name in ("wg", "awg") else "127.0.0.1",
                    "port": {"wg": 31900, "awg": 31902}.get(name, 19090),
                    "network": proto,
                },
            )
        inbounds.append(inbound)

    class Handler(http.server.BaseHTTPRequestHandler):
        @override
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(marker)

    with http.server.ThreadingHTTPServer((public, 19090), Handler) as httpd:
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        with exclusive(lock, identity), running(server, "native") as proc:

            def sockets_ok() -> bool:
                for name, port, proto in entries:
                    if name == "websecure":
                        continue
                    rows = subprocess.check_output(
                        ["ss", "-Hlnp" + proto[0], "sport", "=", ":" + str(port)],
                        text=True,
                    ).splitlines()
                    if (
                        len(rows) != 1
                        or f"pid={proc.pid}," not in rows[0]
                        or f"{public}:{port}" not in rows[0]
                    ):
                        return False
                return True

            deadline = time.monotonic() + 8
            while not sockets_ok():
                if proc.poll() is not None or time.monotonic() > deadline:
                    msg = "native socket identity missing"
                    raise RuntimeError(msg)
                time.sleep(0.05)
            wg_probe()
            tls = ssl.create_default_context(cafile="/run/tls.crt")
            for i, password in enumerate((key, secrets.token_urlsafe(32))):
                request = (
                    hashlib.sha224(password.encode()).hexdigest().encode()
                    + b"\r\n\x01\x01"
                    + socket.inet_aton(public)
                    + struct.pack("!H", 19090)
                    + b"\r\nGET / HTTP/1.0\r\nHost: localhost\r\n\r\n"
                )
                with (
                    socket.create_connection((public, 443), timeout=4) as raw,
                    tls.wrap_socket(raw, server_hostname="localhost") as conn,
                ):
                    conn.sendall(request)
                    response = bytearray()
                    try:
                        while len(response) < RESPONSE_LIMIT:
                            chunk = conn.recv(1024)
                            if not chunk:
                                break
                            response.extend(chunk)
                            if response.endswith(marker):
                                break
                    except ConnectionResetError:
                        if not i:
                            raise
                if i == 0:
                    assert response.startswith(b"HTTP/1.0 200")
                    assert response.endswith(marker)
                else:
                    assert marker not in response
                    assert b"200 OK" not in response
            acquire_return()
            print(
                "Native Xray owns all eight public sockets; "
                "TLS/Trojan client passed; wrong credential rejected"
            )
        httpd.shutdown()
