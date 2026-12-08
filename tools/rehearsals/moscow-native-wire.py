"""Private namespace fixture: exercise the native eight-socket owner and tunnel."""

import contextlib
import hashlib
import ssl
import struct
import http.server
import json
import os
import secrets
import socket
import subprocess
import threading
import time
from pathlib import Path


@contextlib.contextmanager
def running(cfg, name):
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


def verify(public, entries, exclusive, lock, identity, wg_probe, acquire_return):
    """Verify the native wire through the pinned sockets.

    The TLS client is a minimal synthetic Trojan CONNECT with a
    strict private CA and SAN check.
    """
    if (
        socket.gethostname() != "lima-ingress-cni-evening"
        or os.path.samefile("/proc/self/ns/net", "/proc/1/ns/net")
        or os.path.samefile("/proc/self/ns/mnt", "/proc/1/ns/mnt")
    ):
        raise RuntimeError("private disposable namespaces required")
    if (lock.parent / "direct").exists():
        raise RuntimeError("direct admission not fenced")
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
    server = {"inbounds": [], "outbounds": [{"protocol": "freedom"}]}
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
        server["inbounds"].append(inbound)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(marker)

    with http.server.ThreadingHTTPServer((public, 19090), Handler) as httpd:
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        with exclusive(lock, identity), running(server, "native") as proc:

            def sockets_ok():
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
                    raise RuntimeError("native socket identity missing")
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
                        while len(response) < 8192:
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
                    assert response.startswith(b"HTTP/1.0 200") and response.endswith(
                        marker
                    )
                else:
                    assert marker not in response and b"200 OK" not in response
            acquire_return()
            print(
                "Native Xray owns all eight public sockets; TLS/Trojan client passed; wrong credential rejected"
            )
        httpd.shutdown()
