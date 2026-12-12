#!/usr/bin/env python3
"""One fault-injection VM cycle. No production entrypoint or fallback to worker fencing."""

import fcntl
import hmac
import os
import secrets
import socket
import socketserver
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, ClassVar, cast, override

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

LAB = Path("/run/relay-timer-test")
PUBLIC = "91.189.82.238"
CHALLENGE_PORT = 31943
WIRE_PORT = 32083
WIRE_TIMEOUT_SECONDS = 3
NONCE_BYTES = 32
INTERRUPT_DEADLINE_SECONDS = 15


def answer() -> None:
    """Serve the HMAC echo challenge one Lima guest cycle listens to."""

    class Challenge(socketserver.StreamRequestHandler):
        timeout: ClassVar[float | None] = 3.0

        @override
        def handle(self) -> None:
            nonce = self.rfile.read(NONCE_BYTES)
            if len(nonce) == NONCE_BYTES:
                self.wfile.write(hmac.digest((LAB / "secret").read_bytes(), nonce, "sha256"))

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = True

    with Server((PUBLIC, CHALLENGE_PORT), Challenge) as listener:
        listener.serve_forever()


def witness_udp_tunnels(relay: ModuleType) -> None:
    """Run the staged UDP witness script inside the isolated netns."""
    relay.run(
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


def interrupt_release_wait() -> None:
    """Block the interrupt-exercise path until the harness marks release."""
    deadline = time.monotonic() + INTERRUPT_DEADLINE_SECONDS
    released = False
    while not released:
        if time.monotonic() >= deadline:
            message = "fault harness deadline"
            raise RuntimeError(message)
        time.sleep(0.05)
        released = (LAB / "held-release").exists()


def tick() -> None:
    """Drive one staged voter-timer cycle on the isolated fault-injection VM."""
    sys.path.insert(0, "/tmp/cri-stage")
    import relay as r
    from voter_admission import exclusive

    class Cycle(r.Controller):
        def _voter_tick(self) -> None:
            from voter_cycle import advance

            advance(self, self.barrier, self.wire, self.native_pid, cooldown=12)

        def barrier(self) -> "AbstractContextManager[None]":
            policy = cast("dict[str, object]", self.config["direct_voter_gate"])
            return exclusive(
                self.permit.with_name("admission.lock"),
                (policy["device"], policy["inode"]),
            )

        def wire(self) -> None:
            nonce = secrets.token_bytes(NONCE_BYTES)
            with (
                socket.create_connection((PUBLIC, WIRE_PORT), WIRE_TIMEOUT_SECONDS) as sock,
                sock.makefile("rb") as stream,
            ):
                sock.sendall(nonce)
                if not hmac.compare_digest(
                    stream.read(NONCE_BYTES),
                    hmac.digest((LAB / "secret").read_bytes(), nonce, "sha256"),
                ):
                    message = "challenge rejected"
                    raise RuntimeError(message)

            if self.config.get("fixture_udp_witness") is True:
                witness_udp_tunnels(r)
                self.receipt("fixture-tunnels-verified", phase=self.state["mode"])

        @override
        def _held_replacement(self, old: str) -> "dict[str, object]":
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
                interrupt_release_wait()
            return record

        def native_pid(self) -> str:
            """Return the host PID receipt the staged advance treats opaquely."""
            from voter_cycle import native_owner

            return native_owner(
                cast("dict[str, object]", self.config["direct_voter_gate"]),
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
        message = "isolated Lima root required"
        raise RuntimeError(message)
    if sys.argv[1:] == ["answer"]:
        answer()
    elif not sys.argv[1:]:
        tick()
