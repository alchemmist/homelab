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
from typing import cast, override

NAME = "api.socrat.alchemmist.xyz"
BACKEND_COUNT = 3
HTTP_OK = 200
RENEWAL_WARNING_SECONDS = 6
observations: dict[tuple[int, bytes], float] = {}
observation_lock = threading.Lock()
health_allowed: dict[int, threading.Event] = {}
unready: set[int] = set()


def openssl(*args: str) -> None:
    """Run one reviewed openssl CA invocation against the fixture workdir."""
    subprocess.run(
        ["openssl", *args],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def issue(label: str, lifetime: int) -> float:
    """Issue one throwaway leaf and return its expiry timestamp."""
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
        + ("serverAuth\nsubjectAltName=DNS:" + NAME if label == "server" else "clientAuth")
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
    """Recording fixture backend with gated readiness and stick-by-fingerprint."""

    protocol_version = "HTTP/1.1"

    @override
    def log_message(self, *args: object) -> None:
        """Keep the rehearsal stdout clean: access logs stay suppressed."""

    def do_GET(self) -> None:
        """Record readiness proofs and gate the mirrored backend responses."""
        server = cast("http.server.ThreadingHTTPServer", self.server)
        if self.path == "/readyz":
            health_allowed[server.server_port].wait(8)
            peer = cast("ssl.SSLSocket", self.connection)
            cert = peer.getpeercert(binary_form=True)
            assert cert is not None
            fingerprint = hashlib.sha256(cert).digest()
            with observation_lock:
                observations[(server.server_port, fingerprint)] = time.monotonic()
        self.send_response(503 if self.path == "/readyz" and server.server_port in unready else 200)
        self.send_header("X-Fixture-Backend", str(server.server_port))
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")


def port() -> int:
    """Pick one free loopback port for the disposable frontend."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        address = cast("tuple[int, ...]", sock.getsockname())
        return address[1]


def trial(template: str, gate: Path, survivor: int) -> None:
    """Run the full rotation rehearsal against the rendered candidate config."""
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
    ports: list[int] = []
    for _ in range(BACKEND_COUNT):
        b = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Backend)
        ports.append(b.server_port)
        health_allowed[b.server_port] = threading.Event()
        b.socket = srv.wrap_socket(b.socket, server_side=True)
        threading.Thread(target=b.serve_forever, daemon=True).start()
    front = port()
    lines = []
    for source in template.splitlines():
        line = source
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
    procs: list[subprocess.Popen[bytes]] = []

    started: dict[str, float] = {}

    def fingerprint(label: str) -> bytes:
        return hashlib.sha256(ssl.PEM_cert_to_DER_cert(Path(label + ".crt").read_text())).digest()

    def wire_reads(label: str, since: float) -> bool:
        leaf = fingerprint(label)
        with observation_lock:
            return all(observations.get((p, leaf), -1) >= since for p in ports)

    def write_bundle(label: str) -> None:
        Path("next.pem").write_bytes(
            Path(label + ".crt").read_bytes() + Path(label + ".key").read_bytes()
        )
        Path("next.pem").replace("client.pem")

    def start(label: str) -> None:
        write_bundle(label)
        started[label] = time.monotonic()
        Path("cfg").write_text(
            "\n".join(lines).replace(
                "maxconn 256",
                "maxconn 256\n"
                f"    nbthread 1\n    stats socket {Path.cwd()}/stats-{label} level user",
            )
            + "\n"
        )
        exe = shutil.which("haproxy")
        assert exe is not None
        subprocess.run([exe, "-c", "-f", "cfg"], check=True, stdout=subprocess.DEVNULL)
        procs.append(
            subprocess.Popen(
                [exe, "-db", "-f", "cfg"] + (["-sf", str(procs[-1].pid)] if procs else []),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        )

    def states(label: str) -> list[str]:
        """Read the backend statuses from the per-label HAProxy stats socket."""
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(1)
            s.connect("stats-" + label)
            s.sendall(b"show stat\n")
            s.shutdown(socket.SHUT_WR)
            data = s.makefile("r").read().removeprefix("# ")
        rows: list[str] = []
        for record in csv.DictReader(io.StringIO(data)):
            row = cast("dict[str, str]", record)
            if row["svname"].startswith("socrat-"):
                rows.append(row["status"])
        return rows

    def await_state(label: str, state: str) -> None:
        end = time.monotonic() + 8
        while time.monotonic() < end:
            try:
                if states(label) == [state] * 3 and wire_reads(label, started[label]):
                    return
            except OSError:
                pass
            time.sleep(0.15)
        msg = f"{label}: did not reach {state} on all backends"
        raise RuntimeError(msg)

    def ping(s: ssl.SSLSocket) -> int:
        s.sendall(f"GET /hold HTTP/1.1\r\nHost: {NAME}\r\n\r\n".encode())
        assert callable(s.sendall)
        r = http.client.HTTPResponse(s)
        r.begin()
        assert r.status == HTTP_OK
        assert r.read() == b"ok"
        backend = r.getheader("X-Fixture-Backend")
        assert backend is not None
        return int(backend)

    try:
        start("first")

        ctx = ssl.create_default_context(cafile="ca")
        ctx.load_cert_chain("user.crt", "user.key")
        deadline = time.monotonic() + 2
        while not Path("stats-first").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        initial = states("first")
        assert len(initial) == BACKEND_COUNT
        assert all(status.startswith("UP") for status in initial)

        def expect_cold_rejection() -> None:
            try:
                with ctx.wrap_socket(
                    socket.create_connection(("127.0.0.1", front), 1),
                    server_hostname=NAME,
                ) as early:
                    ping(early)
            except (ssl.SSLEOFError, ssl.SSLZeroReturnError, ConnectionResetError):
                return
            msg = "routed client before first readiness proof"
            raise RuntimeError(msg)

        expect_cold_rejection()
        only = ports[survivor]
        others = [p for p in ports if p != only]
        health_allowed[only].set()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and states("first")[survivor] != "UP":
            time.sleep(0.05)
        partial = states("first")
        assert partial[survivor] == "UP"
        assert all(partial[i].startswith("UP ") for i in range(BACKEND_COUNT) if i != survivor)
        expect_cold_rejection()
        unready.update(others)
        for p in others:
            health_allowed[p].set()
        expected = ["UP" if p == only else "DOWN" for p in ports]
        deadline = time.monotonic() + 8
        while states("first") != expected and time.monotonic() < deadline:
            time.sleep(0.05)
        assert states("first") == expected

        def fresh_backend() -> int:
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
            f"single survivor slot {survivor}: 6/6 mTLS requests; "
            "all-down rejected; all slots rejoined",
            flush=True,
        )
        print("cold start: optimistic UP did not admit client TLS", flush=True)
        with ctx.wrap_socket(
            socket.create_connection(("127.0.0.1", front), 2), server_hostname=NAME
        ) as held:
            pinned = ping(held)
            unready.add(pinned)
            expected = ["DOWN" if p == pinned else "UP" for p in ports]
            deadline = time.monotonic() + 8
            while states("first") != expected and time.monotonic() < deadline:
                time.sleep(0.05)
            assert states("first") == expected
            assert {fresh_backend() for _ in range(12)} == set(ports) - {pinned}
            assert ping(held) == pinned
            unready.remove(pinned)
            await_state("first", "UP")
            assert {fresh_backend() for _ in range(9)} == set(ports)
            assert ping(held) == pinned
            print("503 isolated from new connections; held TLS survived exclusion and recovery")
            expiry = issue("second", 16)
            assert fingerprint("first") != fingerprint("second")
            write_bundle("second")
            staged_at = time.monotonic()
            deadline = staged_at + 4
            while not wire_reads("first", staged_at) and time.monotonic() < deadline:
                time.sleep(0.05)
            assert wire_reads("first", staged_at)
            with observation_lock:
                assert not any((p, fingerprint("second")) in observations for p in ports)
            print(
                "PEM replaced without reload: "
                "fresh checks on all slots still presented the old leaf"
            )
            start("second")
            await_state("second", "UP")
            assert ping(held) == pinned
            print(
                "all three backends saw both leaves; established client survived reload",
                flush=True,
            )
            active_pem = Path("client.pem").read_bytes()
            warning, critical, stop = (threading.Event() for _ in range(3))
            Path("ca.key").rename("offline-ca.key")

            def renew() -> int:
                failures = 0
                while not stop.is_set():
                    remaining = expiry - time.time()
                    if remaining <= RENEWAL_WARNING_SECONDS:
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
                    assert warning.wait(16)
                    assert time.time() < expiry
                    assert fresh_backend() in ports
                    assert critical.wait(12)
                    await_state("second", "DOWN")
                    assert Path("client.pem").read_bytes() == active_pem
                    expect_cold_rejection()
                    ping(held)
                    Path("offline-ca.key").replace("ca.key")
                    assert renewal.result(timeout=8) >= 1
                    await_state("replacement", "UP")
                    assert {fresh_backend() for _ in range(9)} == set(ports)
                    ping(held)
                    print(
                        "signer outage: pre-expiry warning, expired clients denied; "
                        "automatic renewal and all three backends recovered"
                    )
                finally:
                    stop.set()
    finally:
        for proc in procs:
            proc.kill()
            proc.wait()


if __name__ == "__main__":
    template = Path("ansible/templates/private-kubernetes-api-candidate.cfg.j2").read_text()
    gate = Path("ansible/files/private-kubernetes-api/first-ready.lua").resolve(strict=True)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--survivor", type=int, choices=range(3), default=0)
    args = parser.parse_args()
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as d:
        os.chdir(d)
        trial(template, gate, args.survivor)
