"""Stop only an owned Linux trial process; test queued and fresh queries after lease expiry."""

import multiprocessing as mp
import os
import signal
import socket
import struct
import tempfile
from contextlib import ExitStack, suppress
from pathlib import Path
from time import sleep
from typing import TYPE_CHECKING, cast

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from renewal_wire import QUESTION, listener

from tools.private_api_dns.fenced_owner import FencedOwner, initialize
from tools.private_api_dns.lease_clock import boot_elapsed
from tools.private_api_dns.shadow import SITES
from tools.private_api_dns.witness_statement import statement

READY_WAIT_SECONDS = 75
STALE_WINDOW_PADDING = 0.3
RESPONSE_BYTES = 512
SOCKET_TIMEOUT_SECONDS = 1
STOP_JOIN_SECONDS = 5
KILL_JOIN_SECONDS = 3

SEED_HEADER = struct.pack("!6H", 111, 256, 1, 0, 0, 0) + QUESTION

if TYPE_CHECKING:
    from multiprocessing.connection import Connection


class Anchor:
    """In-process floor ledger matching the fenced owner's anchor seam."""

    floor = 0

    def check(self, floor: int) -> None:
        """Require the persisted floor to equal the expected generation."""
        assert self.floor == floor

    def advance(self, previous: int, new_floor: int) -> None:
        """Move the persisted floor after re-checking the previous one."""
        self.check(previous)
        self.floor = new_floor


def worker(root: Path, channel: "Connection[object, object]") -> None:
    """Serve a frozen owner in the spawned worker until the parent commands a stop."""
    keys = {w: Ed25519PrivateKey.generate() for w in SITES}
    x = FencedOwner(
        root,
        {w: k.public_key().public_bytes_raw() for w, k in keys.items()},
        anchor=Anchor(),
    )
    try:
        x.begin(1)
        sleep(60)
        nonce = x.begin(1)
        ready = {s: s == "home" for s in SITES}
        for w in ("home", "moscow"):
            x.record(nonce, w, ready, keys[w].sign(statement(w, 1, nonce, ready)))
        assert x.commit(nonce, 0, lambda _, t: ('"1"',) if t == "TXT" else (SITES["home"],))
        current = x.current()
        assert current is not None
        with listener(x.current) as spawned_port:
            channel.send((spawned_port, current.deadline))
            channel.recv()
    finally:
        x.close()


def run() -> None:
    """Freeze the served owner and require silence from queued and fresh queries."""
    with tempfile.TemporaryDirectory() as d, ExitStack() as stack:
        root = Path(d) / "state"
        initialize(root)
        ctx = mp.get_context("spawn")
        parent, child = ctx.Pipe()
        p = ctx.Process(target=worker, args=(root, child))
        p.start()
        child.close()

        def cleanup() -> None:
            """Detach the spawned worker whatever the run's outcome."""
            if p.is_alive():
                p.kill()
            p.join(KILL_JOIN_SECONDS)
            parent.close()

        stack.callback(cleanup)
        assert parent.poll(READY_WAIT_SECONDS)
        port, deadline = cast("tuple[int, float]", parent.recv())
        q = SEED_HEADER

        def request(*, tcp: bool) -> "socket.socket":
            """Open one transport socket and send the seeded query."""
            sock = stack.enter_context(
                socket.socket(type=socket.SOCK_STREAM if tcp else socket.SOCK_DGRAM)
            )
            sock.settimeout(SOCKET_TIMEOUT_SECONDS)
            sock.connect(("127.0.0.1", port))
            sock.sendall((struct.pack("!H", len(q)) if tcp else b"") + q)
            return sock

        for tcp in (False, True):
            served = request(tcp=tcp)
            assert served.recv(RESPONSE_BYTES).endswith(socket.inet_aton(SITES["home"]))
        worker_pid = cast("int", p.pid)
        os.kill(worker_pid, signal.SIGSTOP)
        pid, status = os.waitpid(worker_pid, os.WUNTRACED)
        assert pid == worker_pid
        assert os.WIFSTOPPED(status)
        queued = [request(tcp=tcp) for tcp in (False, True)]
        sleep(max(0, deadline - boot_elapsed()) + STALE_WINDOW_PADDING)
        os.kill(worker_pid, signal.SIGCONT)
        for current in queued + [request(tcp=tcp) for tcp in (False, True)]:
            with suppress(socket.timeout):
                assert not current.recv(RESPONSE_BYTES), "stale DNS bytes after resume"
        parent.send("stop")
        p.join(STOP_JOIN_SECONDS)
        assert p.exitcode == 0
        print(
            "Previously active UDP/TCP endpoint: no reply bytes"
            " to queued or fresh questions after resume",
            flush=True,
        )


if __name__ == "__main__":
    run()
