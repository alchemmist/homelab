"""One fault-injection VM cycle. No production entrypoint or fallback to worker fencing."""

import fcntl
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
                self.wfile.write(hmac.digest((LAB / "secret").read_bytes(), nonce, "sha256"))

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
        def _voter_tick(self):
            from voter_cycle import advance

            advance(self, self.barrier, self.wire, self.native_pid, cooldown=12)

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
            """Build the held replacement, honouring the interrupt markers.

            In interrupt mode the run pauses after the actual
            waiter proof, at the selected boundary.
            """
            record = super()._held_replacement(old)
            if (self.state["mode"] == "native" and (LAB / "interrupt-held").is_file()) or (
                self.state["mode"] == "voter-stopping-native"
                and (LAB / "interrupt-stopped").is_file()
            ):
                (LAB / "held-ready").touch(exist_ok=False)
                deadline = time.monotonic() + 15
                while not (LAB / "held-release").exists():
                    if time.monotonic() >= deadline:
                        raise RuntimeError("fault harness deadline")
                    time.sleep(0.05)
            return record

        def native_pid(self):
            from voter_cycle import native_owner

            return native_owner(
                self.config["direct_voter_gate"],
                "/run/cri-xray/app/bin/xray-linux-arm64",
                PUBLIC,
            )

    with (r.ROOT / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        c = Cycle()
        c.config["timer_policy"] = "workload-only-v1"
        c.tick()


if __name__ == "__main__":
    if socket.gethostname() != "lima-ingress-cni-evening" or os.geteuid() != 0:
        raise RuntimeError("isolated Lima root required")
    if sys.argv[1:] == ["answer"]:
        answer()
    elif not sys.argv[1:]:
        tick()
