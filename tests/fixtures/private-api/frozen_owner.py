"""Stop only an owned Linux trial process; test queued and fresh queries after lease expiry."""

import multiprocessing as mp
import os
import signal
import socket
import struct
import tempfile
import time
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from renewal_wire import QUESTION, listener

from tools.private_api_dns.fenced_owner import FencedOwner, initialize
from tools.private_api_dns.lease_clock import boot_elapsed
from tools.private_api_dns.shadow import SITES
from tools.private_api_dns.witness_statement import statement


class Anchor:
    floor = 0

    def check(self, floor):
        assert self.floor == floor

    def advance(self, previous, new):
        self.check(previous)
        self.floor = new


def worker(root, channel):
    keys = {w: Ed25519PrivateKey.generate() for w in SITES}
    x = FencedOwner(
        root,
        {w: k.public_key().public_bytes_raw() for w, k in keys.items()},
        anchor=Anchor(),
    )
    try:
        x.begin(1)
        time.sleep(60)
        nonce = x.begin(1)
        ready = {s: s == "home" for s in SITES}
        for w in ("home", "moscow"):
            x.record(nonce, w, ready, keys[w].sign(statement(w, 1, nonce, ready)))
        assert x.commit(
            nonce, 0, lambda _, t: ('"1"',) if t == "TXT" else (SITES["home"],)
        )
        with listener(x.current) as port:
            channel.send((port, x.current().deadline))
            channel.recv()
    finally:
        x.close()


def run():
    from contextlib import ExitStack

    with tempfile.TemporaryDirectory() as d, ExitStack() as stack:
        root = Path(d) / "state"
        initialize(root)
        ctx = mp.get_context("spawn")
        parent, child = ctx.Pipe()
        p = ctx.Process(target=worker, args=(root, child))
        p.start()
        child.close()

        def cleanup():
            if p.is_alive():
                p.kill()
            p.join(3)
            parent.close()

        stack.callback(cleanup)
        assert parent.poll(75)
        port, deadline = parent.recv()
        q = struct.pack("!6H", 111, 256, 1, 0, 0, 0) + QUESTION

        def request(tcp):
            s = stack.enter_context(
                socket.socket(type=socket.SOCK_STREAM if tcp else socket.SOCK_DGRAM)
            )
            s.settimeout(1)
            s.connect(("127.0.0.1", port))
            s.sendall((struct.pack("!H", len(q)) if tcp else b"") + q)
            return s

        for tcp in (False, True):
            assert request(tcp).recv(512).endswith(socket.inet_aton(SITES["home"]))
        os.kill(p.pid, signal.SIGSTOP)
        pid, status = os.waitpid(p.pid, os.WUNTRACED)
        assert pid == p.pid and os.WIFSTOPPED(status)
        queued = [request(tcp) for tcp in (False, True)]
        time.sleep(max(0, deadline - boot_elapsed()) + 0.3)
        os.kill(p.pid, signal.SIGCONT)
        for s in queued + [request(tcp) for tcp in (False, True)]:
            try:
                assert not s.recv(512), "stale DNS bytes after resume"
            except socket.timeout:
                pass
        parent.send("stop")
        p.join(5)
        assert p.exitcode == 0
        print(
            "Previously active UDP/TCP endpoint: no reply bytes to queued or fresh questions after resume",
            flush=True,
        )


if __name__ == "__main__":
    run()
