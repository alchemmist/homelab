"""Can a delayed admission write reopen an expired, pre-armed kernel window?"""

import multiprocessing as mp
import os
import secrets
import signal
import subprocess as sp
import tempfile
import time
from pathlib import Path

from kernel_expiry import PORT, dig, nft, require_private_netns

from tools.private_api_dns.leased_source import corefile

TABLE = "inet private_api_trial"


def window(tag, seconds):
    # Window creation completes BEFORE issuing the round challenge. Only the
    # selector changes on admission; never refresh this window for an old tag.
    lines = [
        f"add set {TABLE} w_{tag} {{ type inet_service; flags timeout; }}",
        f"add set {TABLE} a_{tag} {{ type inet_service; }}",
        f"add element {TABLE} w_{tag} {{ {PORT} timeout {seconds}s }}",
    ]
    return "\n".join(lines)


def select_rules(tag):
    lines = [f"flush chain {TABLE} out"]
    for proto in ("udp", "tcp"):
        lines.extend(
            [
                f"add rule {TABLE} out {proto} sport {PORT} {proto} sport @w_{tag} {proto} sport @a_{tag} accept",
                f"add rule {TABLE} out {proto} sport {PORT} counter drop",
            ]
        )
    return "\n".join(lines)


def arm(tag, seconds):
    nft(window(tag, seconds) + "\n" + select_rules(tag))


def admission(tag):
    return f"add element {TABLE} a_{tag} {{ {PORT} }}"


def delayed(request, pipe):
    # Freeze after the exact mutation is prepared, not before a userspace TTL check.
    pipe.send("ready")
    os.kill(os.getpid(), signal.SIGSTOP)
    nft(request)
    pipe.send("applied")


def check(expected):
    for tcp in (False, True):
        assert dig(PORT, tcp) == expected


def main():
    require_private_netns()
    sp.run(["ip", "link", "set", "lo", "up"], check=True)
    nft(
        f"add table {TABLE}\nadd chain {TABLE} out {{ type filter hook output priority filter; policy accept; }}"
    )
    first, second, third = (secrets.token_hex(8) for _ in range(3))
    workers = []
    with tempfile.TemporaryDirectory() as work:
        cfg = Path(work) / "Corefile"
        cfg.write_text(corefile("home", PORT))
        arm(first, 8)
        proc = sp.Popen(["coredns", "-conf", cfg])

        def pause(tag):
            ctx = mp.get_context("spawn")
            r, w = ctx.Pipe(False)
            worker = ctx.Process(target=delayed, args=(admission(tag), w))
            worker.start()
            w.close()
            workers.append((worker, r))
            assert r.poll(3) and r.recv() == "ready"
            pid, status = os.waitpid(worker.pid, os.WUNTRACED)
            assert pid == worker.pid and os.WIFSTOPPED(status)
            return worker, r

        def resume(pair):
            worker, r = pair
            os.kill(worker.pid, signal.SIGCONT)
            assert r.poll(4) and r.recv() == "applied"
            worker.join(3)
            assert worker.exitcode == 0

        try:
            time.sleep(0.5)
            check(False)
            old = pause(first)
            time.sleep(8.1)
            resume(old)
            check(False)
            print(
                "expired window stayed closed after successful late admission write",
                flush=True,
            )
            arm(second, 10)
            old = pause(second)
            arm(third, 12)
            resume(old)
            check(False)
            print("superseded admission could not authorize a new window", flush=True)
            nft(admission(third))
            check(True)
            assert proc.poll() is None
            print(
                "only the current window and matching admission returned Home over UDP/TCP",
                flush=True,
            )
        finally:
            for worker, r in workers:
                if worker.is_alive():
                    worker.kill()
                worker.join(3)
                r.close()
            proc.terminate()
            proc.wait(timeout=4)


if __name__ == "__main__":
    main()
