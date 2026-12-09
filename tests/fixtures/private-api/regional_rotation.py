"""Exercise a rendered loopback regional HAProxy with disposable mTLS identities."""

import csv
import http.client
import http.server
import io
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

NAME = "api.socrat.alchemmist.xyz"
seen = set()
health_allowed = {}


def openssl(*args):
    subprocess.run(
        ["openssl", *args],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def issue(label, lifetime):
    openssl(
        "req",
        "-new",
        "-newkey",
        "ec",
        "-pkeyopt",
        "ec_paramgen_curve:prime256v1",
        "-nodes",
        "-subj",
        f"/CN={label}",
        "-keyout",
        label + ".key",
        "-out",
        label + ".csr",
    )
    end = datetime.now(UTC) + timedelta(seconds=lifetime)
    Path("ext").write_text(
        "basicConstraints=CA:FALSE\nkeyUsage=digitalSignature\nextendedKeyUsage="
        + (
            "serverAuth\nsubjectAltName=DNS:" + NAME
            if label == "server"
            else "clientAuth"
        )
        + "\n"
    )
    openssl(
        "x509",
        "-req",
        "-in",
        label + ".csr",
        "-CA",
        "ca",
        "-CAkey",
        "ca.key",
        "-CAcreateserial",
        "-extfile",
        "ext",
        "-not_after",
        end.strftime("%Y%m%d%H%M%SZ"),
        "-out",
        label + ".crt",
    )
    return end.timestamp()


class Backend(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        cn = dict(
            entry
            for group in self.connection.getpeercert()["subject"]
            for entry in group
        )["commonName"]
        if self.path == "/readyz":
            health_allowed[self.server.server_port].wait(8)
        seen.add((self.server.server_port, cn))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def trial(template, gate):
    openssl(
        "req",
        "-x509",
        "-newkey",
        "ec",
        "-pkeyopt",
        "ec_paramgen_curve:prime256v1",
        "-nodes",
        "-days",
        "1",
        "-subj",
        "/CN=fixture-ca",
        "-addext",
        "basicConstraints=critical,CA:TRUE",
        "-addext",
        "keyUsage=critical,keyCertSign,cRLSign",
        "-keyout",
        "ca.key",
        "-out",
        "ca",
    )
    for label in ("server", "user", "first"):
        issue(label, 120)
    srv = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv.load_cert_chain("server.crt", "server.key")
    srv.load_verify_locations("ca")
    srv.verify_mode = ssl.CERT_REQUIRED
    ports = []
    for _ in range(3):
        b = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Backend)
        ports.append(b.server_port)
        health_allowed[b.server_port] = threading.Event()
        b.socket = srv.wrap_socket(b.socket, server_side=True)
        threading.Thread(target=b.serve_forever, daemon=True).start()
    front = port()
    lines = []
    for line in template.splitlines():
        if line.strip().startswith("bind {{"):
            line = f"    bind 127.0.0.1:{front}"
        if "tcp-request connection reject unless { src" in line:
            line = "    tcp-request connection reject unless { src 127.0.0.1/32 }"
        for ip, p in zip(("1", "3", "41"), ports, strict=True):
            line = line.replace(f"10.250.0.{ip}:6443", f"127.0.0.1:{p}")
        lines.append(
            line.replace("/etc/private-api/cluster-ca.pem", "ca")
            .replace("/etc/private-api/readyz-client.pem", "client.pem")
            .replace("inter 3s", "inter 500ms")
            .replace("/etc/private-api/first-ready.lua", str(gate))
        )
    procs = []

    def start(label):
        Path("next.pem").write_bytes(
            Path(label + ".crt").read_bytes() + Path(label + ".key").read_bytes()
        )
        os.replace("next.pem", "client.pem")
        Path("cfg").write_text(
            "\n".join(lines).replace(
                "maxconn 256",
                f"maxconn 256\n    stats socket {os.getcwd()}/stats-{label} level user",
            )
            + "\n"
        )
        exe = shutil.which("haproxy")
        subprocess.run([exe, "-c", "-f", "cfg"], check=True, stdout=subprocess.DEVNULL)
        procs.append(
            subprocess.Popen(
                [exe, "-db", "-f", "cfg"]
                + (["-sf", str(procs[-1].pid)] if procs else []),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        )

    def states(label):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(1)
            s.connect("stats-" + label)
            s.sendall(b"show stat\n")
            s.shutdown(socket.SHUT_WR)
            data = s.makefile("r").read().removeprefix("# ")
        return [
            r["status"]
            for r in csv.DictReader(io.StringIO(data))
            if r["svname"].startswith("socrat-")
        ]

    def await_state(label, state):
        end = time.monotonic() + 8
        while time.monotonic() < end:
            try:
                if states(label) == [state] * 3 and all(
                    (p, label) in seen for p in ports
                ):
                    return
            except OSError:
                pass
            time.sleep(0.15)
        raise RuntimeError(f"{label}: did not reach {state} on all backends")

    def ping(s):
        s.sendall(f"GET /hold HTTP/1.1\r\nHost: {NAME}\r\n\r\n".encode())
        r = http.client.HTTPResponse(s)
        r.begin()
        assert r.status == 200 and r.read() == b"ok"

    try:
        start("first")

        ctx = ssl.create_default_context(cafile="ca")
        ctx.load_cert_chain("user.crt", "user.key")
        deadline = time.monotonic() + 2
        while not Path("stats-first").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        initial = states("first")
        assert len(initial) == 3 and all(status.startswith("UP") for status in initial)

        def expect_cold_rejection():
            try:
                with ctx.wrap_socket(
                    socket.create_connection(("127.0.0.1", front), 1),
                    server_hostname=NAME,
                ) as early:
                    ping(early)
            except (ssl.SSLEOFError, ConnectionResetError):
                return
            raise RuntimeError("routed client before first readiness proof")

        expect_cold_rejection()
        health_allowed[ports[0]].set()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and states("first")[0] != "UP":
            time.sleep(0.05)
        partial = states("first")
        assert partial[0] == "UP" and all(s.startswith("UP ") for s in partial[1:])
        expect_cold_rejection()
        for ready in health_allowed.values():
            ready.set()
        await_state("first", "UP")
        print("cold start: optimistic UP did not admit client TLS", flush=True)
        with ctx.wrap_socket(
            socket.create_connection(("127.0.0.1", front), 2), server_hostname=NAME
        ) as held:
            ping(held)
            expiry = issue("second", 12)
            start("second")
            await_state("second", "UP")
            ping(held)
            print(
                "all three backends saw both leaves; established client survived reload",
                flush=True,
            )
            time.sleep(max(0, expiry - time.time() + 1))
            await_state("second", "DOWN")
            ping(held)
            try:
                with ctx.wrap_socket(
                    socket.create_connection(("127.0.0.1", front), 2),
                    server_hostname=NAME,
                ) as fresh:
                    ping(fresh)
            except OSError:
                pass
            else:
                raise RuntimeError("expired probe still admitted a new connection")
            print(
                "expired probe: all three DOWN; new client denied; original stream still usable"
            )
    finally:
        for proc in procs:
            proc.kill()
            proc.wait()


if __name__ == "__main__":
    template = Path(
        "ansible/templates/private-kubernetes-api-candidate.cfg.j2"
    ).read_text()
    gate = Path("ansible/files/private-kubernetes-api/first-ready.lua").resolve(
        strict=True
    )
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as d:
        os.chdir(d)
        trial(template, gate)
