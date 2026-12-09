#!/usr/bin/env python3
"""Disposable systemd timer evidence: no HOME witness, mixed failures, no CRI owner."""

import contextlib
import json
import os
import shutil
import socket
import socketserver
import ssl
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import cast, override

LAB = Path("/run/relay-timer-test")
ROOT = Path("/var/lib/homelab-vpn-transit/relay-failover")
CONFIG = Path("/etc/homelab-vpn-transit/failover.json")
NS = "relay-timer-test"
UNIT = "relay-timer-test"
PUBLIC = "91.189.82.238"
UP = "10.250.0.2"
HTTPS_PORT = 443
FORBIDDEN = 403
SWITCHING_PROTOCOLS = 101
SEEDED_FAILURES = 4
RESET_REFUSALS = 0
LONE_REFUSAL = 1
DEFERRED_RECEIPTS = 1
OBSERVE_SECONDS = 35.0


def report(message: object, *, flush: bool = False) -> None:
    """Emit one rehearsal observation line to stdout."""
    sys.stdout.write(f"{message}\n")
    if flush:
        sys.stdout.flush()


def require(condition: object, message: str) -> None:
    """Enforce a rehearsal invariant, failing with the given message."""
    if not condition:
        raise RuntimeError(message)


def field_map(value: object) -> dict[str, object]:
    """Narrow a decoded JSON object for typed access."""
    return cast("dict[str, object]", value)


def serve() -> None:
    """Serve synthetic upstream endpoints inside the private fixture namespace."""
    if Path("/proc/self/ns/net").samefile("/proc/1/ns/net"):
        failure = "private namespace required"
        raise RuntimeError(failure)

    class Handler(socketserver.BaseRequestHandler):
        @override
        def handle(self) -> None:
            """Answer one request on the HTTPS port with a canned HTTP status."""
            server = cast("socketserver.ThreadingTCPServer", self.server)
            host, port = cast("tuple[str, int]", server.server_address)
            if port != HTTPS_PORT:
                return
            with tls.wrap_socket(self.request, server_side=True) as conn:
                conn.recv(4096)
                status = (
                    b"403 Forbidden"
                    if host == PUBLIC and (LAB / "bad").exists()
                    else b"101 Switching Protocols"
                )
                conn.sendall(b"HTTP/1.1 " + status + b"\r\n\r\n")

    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(LAB / "crt", LAB / "key")

    class Listener(socketserver.ThreadingTCPServer):
        allow_reuse_address = True

    def listen(host: str, port: int) -> socketserver.ThreadingTCPServer:
        """Bind one threaded fixture listener in the background."""
        srv = Listener((host, port), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    servers = [listen(UP, p) for p in (32053, 32083, 32084, HTTPS_PORT)]
    pub: socketserver.ThreadingTCPServer | None = listen(PUBLIC, HTTPS_PORT)
    del servers
    while True:
        if (LAB / "withdraw").exists() and pub:
            pub.shutdown()
            pub.server_close()
            pub = None
        elif not (LAB / "withdraw").exists() and pub is None:
            pub = listen(PUBLIC, HTTPS_PORT)
        time.sleep(0.05)


def cmd(*a: str) -> str:
    """Run one fixture command and return its stripped stdout."""
    return subprocess.check_output(
        a, text=True, stderr=subprocess.PIPE, timeout=20
    ).strip()


def observe(
    check: Callable[[dict[str, object]], object],
) -> dict[str, object]:
    """Poll the persisted state until check passes, asserting invariants."""
    until = time.monotonic() + OBSERVE_SECONDS
    while time.monotonic() < until:
        s = field_map(json.loads((ROOT / "state.json").read_text()))
        require(
            s["mode"] == "kubernetes" and not (ROOT / "fallback.active").exists(),
            "controller must stay in kubernetes mode without a fallback marker",
        )
        if check(s):
            return s
        time.sleep(0.05)
    failure = "state evidence deadline"
    raise RuntimeError(failure)


def healthy_probe(s: dict[str, object]) -> bool:
    """Report the healthy seeded state after timer startup."""
    return bool(s.get("healthy")) and s.get("direct_refusals") == RESET_REFUSALS


def forbidden_probe(s: dict[str, object]) -> bool:
    """Report the seeded failures with a 403-only upstream answer."""
    return (
        s["failures"] == SEEDED_FAILURES
        and s["direct_refusals"] == RESET_REFUSALS
        and field_map(s["last_probe"]).get("http_status") == FORBIDDEN
    )


def lonely_refusal(s: dict[str, object]) -> bool:
    """Report the first direct refusal without any activation hold."""
    return s["direct_refusals"] == LONE_REFUSAL and not s.get("activation_hold")


def refusal_recovered(s: dict[str, object]) -> bool:
    """Report the reset refusal while the upstream still answers 403."""
    return (
        s["direct_refusals"] == RESET_REFUSALS
        and field_map(s["last_probe"]).get("http_status") == FORBIDDEN
    )


def deferred_diagnosis(s: dict[str, object]) -> bool:
    """Report the owner-unverified deferral blocking withdrawal."""
    return s.get("activation_hold") == "withdrawal-deferred-owner-unverified"


def recovered(s: dict[str, object]) -> bool:
    """Report the fully healthy state after the hold clears."""
    return (
        bool(s["healthy"])
        and not s.get("activation_hold")
        and s["direct_refusals"] == RESET_REFUSALS
    )


def start_fixture() -> contextlib.ExitStack:
    """Create the fixture paths, network namespace and systemd timer units."""
    stack = contextlib.ExitStack()
    LAB.mkdir(mode=0o700)
    stack.callback(shutil.rmtree, LAB)
    ROOT.mkdir(parents=True)
    stack.callback(shutil.rmtree, ROOT.parent)
    CONFIG.parent.mkdir()
    stack.callback(shutil.rmtree, CONFIG.parent)
    CONFIG.write_text(
        json.dumps(
            {
                "cluster_public_owner": "traefik-direct",
                "verify_cni_release": True,
                "persistent_witness": True,
                "warm_return_enabled": True,
                "ws_path": "/fixture",
            }
        )
    )
    (ROOT / "state.json").write_text(
        json.dumps(
            {
                "mode": "kubernetes",
                "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                "failures": SEEDED_FAILURES,
            }
        )
    )
    cmd(
        "openssl",
        "req",
        "-new",
        "-newkey",
        "rsa:2048",
        "-x509",
        "-nodes",
        "-days",
        "1",
        "-subj",
        "/CN=vpn.alchemmist.xyz",
        "-addext",
        "subjectAltName=DNS:vpn.alchemmist.xyz",
        "-out",
        str(LAB / "crt"),
        "-keyout",
        str(LAB / "key"),
    )
    cmd("ip", "netns", "add", NS)
    stack.callback(cmd, "ip", "netns", "del", NS)
    for ip in (UP, PUBLIC, "10.250.0.40"):
        cmd("ip", "-n", NS, "addr", "add", ip + "/32", "dev", "lo")
    cmd("ip", "-n", NS, "link", "set", "lo", "up")
    proc = subprocess.Popen(
        ["ip", "netns", "exec", NS, sys.executable, __file__, "serve"]
    )
    stack.callback(proc.wait, 5)
    stack.callback(proc.terminate)

    def remove_units() -> None:
        """Stop the fixture timer and unlink its units, then reload systemd."""
        cmd("systemctl", "stop", UNIT + ".timer", UNIT + ".service")
        (Path("/run/systemd/system") / (UNIT + ".timer")).unlink()
        (Path("/run/systemd/system") / (UNIT + ".service")).unlink()
        cmd("systemctl", "daemon-reload")

    unit = Path("/run/systemd/system") / UNIT
    unit.with_suffix(".service").write_text(
        "[Service]\n"
        "Type=oneshot\n"
        f"NetworkNamespacePath=/run/netns/{NS}\n"
        f"Environment=SSL_CERT_FILE={LAB}/crt\n"
        "ExecStart=/usr/bin/python3 -I /tmp/timer-runtime/relay.py tick\n"
    )
    unit.with_suffix(".timer").write_text(
        "[Timer]\nOnActiveSec=1s\nOnUnitInactiveSec=1s\nAccuracySec=50ms\n"
    )
    stack.callback(remove_units)
    cmd("systemctl", "daemon-reload")
    cmd("systemctl", "start", UNIT + ".timer")
    return stack


def run() -> None:
    """Drive the mixed-failure timer rehearsal from healthy to deferred."""
    if ROOT.parent.exists() or CONFIG.parent.exists() or LAB.exists():
        failure = "fixture paths occupied"
        raise RuntimeError(failure)
    with start_fixture():
        observe(healthy_probe)
        (LAB / "bad").touch()
        observe(forbidden_probe)
        (LAB / "withdraw").touch()
        observe(lonely_refusal)
        (LAB / "withdraw").unlink()
        observe(refusal_recovered)
        (LAB / "withdraw").touch()
        s = observe(deferred_diagnosis)
        diagnosis = field_map(s["failure_diagnosis"])
        require(
            s["direct_refusals"] == SEEDED_FAILURES
            and field_map(diagnosis["upstream_probe"]).get("http_status")
            == SWITCHING_PROTOCOLS,
            "four refusals with a healthy upstream should defer on owner proof",
        )
        (LAB / "bad").unlink()
        (LAB / "withdraw").unlink()
        observe(recovered)
        require(
            len(list(ROOT.glob("*-withdrawal-deferred-owner-unverified.json")))
            == DEFERRED_RECEIPTS,
            "exactly one deferral receipt should be persisted",
        )
        report(
            "systemd timer: 403 never fenced; lone refusal reset; four refusals "
            "plus healthy upstream but unknown owner deferred; recovery cleared hold"
        )


def main_dispatch() -> None:
    """Dispatch to the serve worker or the full rehearsal run."""
    if socket.gethostname() != "lima-ingress-cni-evening" or os.geteuid() != 0:
        failure = "disposable Lima root required"
        raise RuntimeError(failure)
    if sys.argv[1:] == ["serve"]:
        serve()
    elif not sys.argv[1:]:
        run()


if __name__ == "__main__":
    main_dispatch()
