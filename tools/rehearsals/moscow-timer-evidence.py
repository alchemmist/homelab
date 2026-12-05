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
from pathlib import Path

LAB = Path("/run/relay-timer-test")
ROOT = Path("/var/lib/homelab-vpn-transit/relay-failover")
CONFIG = Path("/etc/homelab-vpn-transit/failover.json")
NS = "relay-timer-test"
UNIT = "relay-timer-test"
PUBLIC = "91.189.82.238"
UP = "10.250.0.2"


def serve():
    if os.path.samefile("/proc/self/ns/net", "/proc/1/ns/net"):
        raise RuntimeError("private namespace required")

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            host, port = self.server.server_address
            if port != 443:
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

    def listen(host, port):
        srv = Listener((host, port), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    servers = [listen(UP, p) for p in (32053, 32083, 32084, 443)]
    pub = listen(PUBLIC, 443)
    while True:
        if (LAB / "withdraw").exists() and pub:
            pub.shutdown()
            pub.server_close()
            pub = None
        elif not (LAB / "withdraw").exists() and pub is None:
            pub = listen(PUBLIC, 443)
        time.sleep(0.05)


def run():
    def cmd(*a):
        return subprocess.check_output(
            a, text=True, stderr=subprocess.PIPE, timeout=20
        ).strip()

    if ROOT.parent.exists() or CONFIG.parent.exists() or LAB.exists():
        raise RuntimeError("fixture paths occupied")
    with contextlib.ExitStack() as stack:
        LAB.mkdir(mode=0o700)
        stack.callback(shutil.rmtree, LAB)
        ROOT.mkdir(parents=True)
        stack.callback(shutil.rmtree, ROOT.parent)
        CONFIG.parent.mkdir()
        stack.callback(shutil.rmtree, CONFIG.parent)
        CONFIG.write_text(
            json.dumps(
                dict(
                    cluster_public_owner="traefik-direct",
                    verify_cni_release=True,
                    persistent_witness=True,
                    warm_return_enabled=True,
                    ws_path="/fixture",
                )
            )
        )
        (ROOT / "state.json").write_text(
            json.dumps(
                dict(
                    mode="kubernetes",
                    boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                    failures=4,
                )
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

        def remove_units():
            cmd("systemctl", "stop", UNIT + ".timer", UNIT + ".service")
            (Path("/run/systemd/system") / (UNIT + ".timer")).unlink()
            (Path("/run/systemd/system") / (UNIT + ".service")).unlink()
            cmd("systemctl", "daemon-reload")

        unit = Path("/run/systemd/system") / UNIT
        unit.with_suffix(".service").write_text(
            f"[Service]\nType=oneshot\nNetworkNamespacePath=/run/netns/{NS}\nEnvironment=SSL_CERT_FILE={LAB}/crt\nExecStart=/usr/bin/python3 -I /tmp/timer-runtime/relay.py tick\n"
        )
        unit.with_suffix(".timer").write_text(
            "[Timer]\nOnActiveSec=1s\nOnUnitInactiveSec=1s\nAccuracySec=50ms\n"
        )
        stack.callback(remove_units)
        cmd("systemctl", "daemon-reload")
        cmd("systemctl", "start", UNIT + ".timer")

        def observe(check):
            until = time.monotonic() + 35
            while time.monotonic() < until:
                s = json.loads((ROOT / "state.json").read_text())
                assert (
                    s["mode"] == "kubernetes"
                    and not (ROOT / "fallback.active").exists()
                )
                if check(s):
                    return s
                time.sleep(0.05)
            raise RuntimeError("state evidence deadline")

        observe(lambda s: s.get("healthy") and s.get("direct_refusals") == 0)
        (LAB / "bad").touch()
        observe(
            lambda s: (
                s["failures"] == 4
                and s["direct_refusals"] == 0
                and s["last_probe"].get("http_status") == 403
            )
        )
        (LAB / "withdraw").touch()
        observe(lambda s: s["direct_refusals"] == 1 and not s.get("activation_hold"))
        (LAB / "withdraw").unlink()
        observe(
            lambda s: (
                s["direct_refusals"] == 0 and s["last_probe"].get("http_status") == 403
            )
        )
        (LAB / "withdraw").touch()
        s = observe(
            lambda s: s.get("activation_hold") == "withdrawal-deferred-owner-unverified"
        )
        assert (
            s["direct_refusals"] == 4
            and s["failure_diagnosis"]["upstream_probe"]["http_status"] == 101
        )
        (LAB / "bad").unlink()
        (LAB / "withdraw").unlink()
        observe(
            lambda s: (
                s["healthy"]
                and not s.get("activation_hold")
                and s["direct_refusals"] == 0
            )
        )
        assert len(list(ROOT.glob("*-withdrawal-deferred-owner-unverified.json"))) == 1
        print(
            "systemd timer: 403 never fenced; lone refusal reset; four refusals plus healthy upstream but unknown owner deferred; recovery cleared hold"
        )


if __name__ == "__main__":
    if socket.gethostname() != "lima-ingress-cni-evening" or os.geteuid() != 0:
        raise RuntimeError("disposable Lima root required")
    if sys.argv[1:] == ["serve"]:
        serve()
    elif not sys.argv[1:]:
        run()
