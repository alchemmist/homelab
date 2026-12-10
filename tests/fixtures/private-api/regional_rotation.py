"""Exercise a rendered loopback regional HAProxy with disposable mTLS identities."""

import argparse
import csv
import hashlib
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
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

NAME = "api.socrat.alchemmist.xyz"
observations = {}
observation_lock = threading.Lock()
health_allowed = {}
unready = set()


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
        f"/CN={label if label in ('server', 'user') else 'socrat-api-readyz-fixture'}",
        "-keyout",
        label + ".key",
        "-out",
        label + ".csr",
    )
    end = datetime.now(UTC) + timedelta(seconds=lifetime)
    Path("ext").write_text(
        "[leaf]\nbasicConstraints=CA:FALSE\nkeyUsage=digitalSignature\nextendedKeyUsage="
        + (
            "serverAuth\nsubjectAltName=DNS:" + NAME
            if label == "server"
            else "clientAuth"
        )
        + "\n"
    )
    openssl(
        "ca",
        "-batch",
        "-notext",
        "-config",
        "fixture-ca.cnf",
        "-in",
        label + ".csr",
        "-extfile",
        "ext",
        "-extensions",
        "leaf",
        "-enddate",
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
        if self.path == "/readyz":
            health_allowed[self.server.server_port].wait(8)
            fingerprint = hashlib.sha256(
                self.connection.getpeercert(binary_form=True)
            ).digest()
            with observation_lock:
                observations[(self.server.server_port, fingerprint)] = time.monotonic()
        self.send_response(
            503
            if self.path == "/readyz" and self.server.server_port in unready
            else 200
        )
        self.send_header("X-Fixture-Backend", str(self.server.server_port))
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def trial(template, gate, survivor):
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
    Path("fixture-ca.cnf").write_text(
        "[ca]\ndefault_ca=issuer\n[issuer]\nunique_subject=no\ndatabase=index\nserial=serial\n"
        "new_certs_dir=.\ncertificate=ca\nprivate_key=ca.key\ndefault_md=sha256\n"
        "policy=subject\n[subject]\ncommonName=supplied\n"
    )
    Path("index").touch()
    Path("serial").write_text("01\n")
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

    started = {}

    def fingerprint(label):
        return hashlib.sha256(
            ssl.PEM_cert_to_DER_cert(Path(label + ".crt").read_text())
        ).digest()

    def wire_reads(label, since):
        leaf = fingerprint(label)
        with observation_lock:
            return all(observations.get((p, leaf), -1) >= since for p in ports)

    def write_bundle(label):
        Path("next.pem").write_bytes(
            Path(label + ".crt").read_bytes() + Path(label + ".key").read_bytes()
        )
        os.replace("next.pem", "client.pem")

    def start(label):
        write_bundle(label)
        started[label] = time.monotonic()
        Path("cfg").write_text(
            "\n".join(lines).replace(
                "maxconn 256",
                f"maxconn 256\n    nbthread 1\n    stats socket {os.getcwd()}/stats-{label} level user",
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
                if states(label) == [state] * 3 and wire_reads(label, started[label]):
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
        return int(r.getheader("X-Fixture-Backend"))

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
            except (ssl.SSLEOFError, ssl.SSLZeroReturnError, ConnectionResetError):
                return
            raise RuntimeError("routed client before first readiness proof")

        expect_cold_rejection()
        only = ports[survivor]
        others = [p for p in ports if p != only]
        health_allowed[only].set()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and states("first")[survivor] != "UP":
            time.sleep(0.05)
        partial = states("first")
        assert partial[survivor] == "UP" and all(
            partial[i].startswith("UP ") for i in range(3) if i != survivor
        )
        expect_cold_rejection()
        unready.update(others)
        for p in others:
            health_allowed[p].set()
        expected = ["UP" if p == only else "DOWN" for p in ports]
        deadline = time.monotonic() + 8
        while states("first") != expected and time.monotonic() < deadline:
            time.sleep(0.05)
        assert states("first") == expected

        def fresh_backend():
            with ctx.wrap_socket(
                socket.create_connection(("127.0.0.1", front), 2), server_hostname=NAME
            ) as s:
                return ping(s)

        assert [fresh_backend() for _ in range(6)] == [only] * 6
        unready.add(only)
        await_state("first", "DOWN")
        expect_cold_rejection()
        unready.clear()
        await_state("first", "UP")
        assert {fresh_backend() for _ in range(9)} == set(ports)
        print(
            f"single survivor slot {survivor}: 6/6 mTLS requests; all-down rejected; all slots rejoined",
            flush=True,
        )
        print("cold start: optimistic UP did not admit client TLS", flush=True)
        with ctx.wrap_socket(
            socket.create_connection(("127.0.0.1", front), 2), server_hostname=NAME
        ) as held:
            ping(held)
            expiry = issue("second", 16)
            assert fingerprint("first") != fingerprint("second")
            write_bundle("second")
            staged_at = time.monotonic()
            deadline = staged_at + 4
            while not wire_reads("first", staged_at) and time.monotonic() < deadline:
                time.sleep(0.05)
            assert wire_reads("first", staged_at)
            with observation_lock:
                assert not any(
                    (p, fingerprint("second")) in observations for p in ports
                )
            print(
                "PEM replaced without reload: fresh checks on all slots still presented the old leaf"
            )
            start("second")
            await_state("second", "UP")
            ping(held)
            print(
                "all three backends saw both leaves; established client survived reload",
                flush=True,
            )
            active_pem = Path("client.pem").read_bytes()
            warning, critical, stop = (threading.Event() for _ in range(3))
            Path("ca.key").rename("offline-ca.key")

            def renew():
                failures = 0
                while not stop.is_set():
                    remaining = expiry - time.time()
                    if remaining <= 6:
                        if remaining <= 0:
                            critical.set()
                        else:
                            warning.set()
                        try:
                            issue("replacement", 120)
                        except subprocess.CalledProcessError:
                            failures += 1
                        else:
                            start("replacement")
                            return failures
                    stop.wait(1)
                return failures

            with ThreadPoolExecutor(max_workers=1) as supervisor:
                renewal = supervisor.submit(renew)
                try:
                    assert warning.wait(16) and time.time() < expiry
                    assert fresh_backend() in ports
                    assert critical.wait(12)
                    await_state("second", "DOWN")
                    assert Path("client.pem").read_bytes() == active_pem
                    expect_cold_rejection()
                    ping(held)
                    os.replace("offline-ca.key", "ca.key")
                    assert renewal.result(timeout=8) >= 1
                    await_state("replacement", "UP")
                    assert {fresh_backend() for _ in range(9)} == set(ports)
                    ping(held)
                    print(
                        "signer outage: pre-expiry warning, expired clients denied; automatic renewal and all three backends recovered"
                    )
                finally:
                    stop.set()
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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--survivor", type=int, choices=range(3), default=0)
    args = parser.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as d:
        os.chdir(d)
        trial(template, gate, args.survivor)
