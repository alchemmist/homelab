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
    with socket.socket() as listener:
        listener.bind((PUBLIC, 31943))
        listener.listen()
        while True:
            with listener.accept()[0] as conn, conn.makefile("rb") as stream:
                nonce = stream.read(32)
                if len(nonce) == 32:
                    conn.sendall(
                        hmac.digest((LAB / "secret").read_bytes(), nonce, "sha256")
                    )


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
