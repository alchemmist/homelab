"""One fault-injection VM cycle. No production entrypoint or fallback to worker fencing."""

import fcntl
import hashlib
import hmac
import os
import secrets
import socket
import sys
import time
from pathlib import Path


LAB = Path("/run/relay-timer-test")
PUBLIC = "91.189.82.238"


def answer():
    import socketserver

    class Challenge(socketserver.StreamRequestHandler):
        timeout = 3

        def handle(self):
            nonce = self.rfile.read(32)
            if len(nonce) == 32:
                self.wfile.write(
                    hmac.digest((LAB / "secret").read_bytes(), nonce, "sha256")
                )

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = True

    with Server((PUBLIC, 31943), Challenge) as listener:
        listener.serve_forever()


def tick():
    sys.path.insert(0, "/tmp/cri-stage")
    import relay as r
    from voter_admission import exclusive

    class Cycle(r.Controller):
        def barrier(self):
            policy = self.config["direct_voter_gate"]
            return exclusive(
                self.permit.with_name("admission.lock"),
                (policy["device"], policy["inode"]),
            )

        def wire(self):
            nonce = secrets.token_bytes(32)
            with (
                socket.create_connection((PUBLIC, 32083), 3) as sock,
                sock.makefile("rb") as stream,
            ):
                sock.sendall(nonce)
                if not hmac.compare_digest(
                    stream.read(32),
                    hmac.digest((LAB / "secret").read_bytes(), nonce, "sha256"),
                ):
                    raise RuntimeError("challenge rejected")

            if self.config.get("fixture_udp_witness") is True:
                r.run(
                    [
                        "ip",
                        "netns",
                        "exec",
                        "voter-udp",
                        sys.executable,
                        "-I",
                        "/tmp/moscow-wireguard-peer.py",
                    ],
                    timeout=30,
                )
                self.receipt("fixture-tunnels-verified", phase=self.state["mode"])

        def _held_replacement(self, old):
            record = super()._held_replacement(old)
            if (
                self.state["mode"] == "native" and (LAB / "interrupt-held").is_file()
            ) or (
                self.state["mode"] == "voter-stopping-native"
                and (LAB / "interrupt-stopped").is_file()
            ):
                # Pause after the actual waiter proof, at the selected boundary.
                (LAB / "held-ready").touch(exist_ok=False)
                deadline = time.monotonic() + 15
                while not (LAB / "held-release").exists():
                    if time.monotonic() >= deadline:
                        raise RuntimeError("fault harness deadline")
                    time.sleep(0.05)
            return record

        def native_pid(self):
            pid = r.run(
                ["systemctl", "show", r.NATIVE, "--value", "-p", "MainPID"]
            ).stdout.strip()
            if (
                not pid.isdigit()
                or int(pid) <= 1
                or not Path("/proc", pid, "exe").samefile(
                    "/run/cri-xray/app/bin/xray-linux-arm64"
                )
            ):
                raise RuntimeError("unexpected native executable")
            for proto, ports in [("t", r.TCP), ("u", r.UDP)]:
                for port in ports:
                    rows = r.run(
                        ["ss", "-Hlnp" + proto, "sport", "=", ":" + str(port)]
                    ).stdout.splitlines()
                    if (
                        len(rows) != 1
                        or f"pid={pid}," not in rows[0]
                        or f"{PUBLIC}:{port}" not in rows[0]
                    ):
                        raise RuntimeError("native socket mismatch")
            policy = self.config["direct_voter_gate"]
            if "owner_inode" in policy:
                from direct_sockets import parent_owns_barrier

                if not parent_owns_barrier(
                    Path("/proc/locks").read_text().splitlines(),
                    int(pid),
                    policy["owner_device"],
                    policy["owner_inode"],
                ):
                    raise RuntimeError(
                        "Native process does not own the lifetime interlock"
                    )
            return pid

    with (r.ROOT / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        from voter_cycle import advance

        c = Cycle()
        advance(c, c.barrier, c.wire, c.native_pid, cooldown=12)


if __name__ == "__main__":
    if socket.gethostname() != "lima-ingress-cni-evening" or os.geteuid() != 0:
        raise RuntimeError("isolated Lima root required")
    if sys.argv[1:] == ["answer"]:
        answer()
    elif not sys.argv[1:]:
        tick()
