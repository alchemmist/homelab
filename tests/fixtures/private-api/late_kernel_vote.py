"""Can a delayed admission write reopen an expired, pre-armed kernel window."""

from __future__ import annotations

import multiprocessing as mp
import os
import secrets
import signal
import subprocess as sp
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from multiprocessing.connection import Connection
    from multiprocessing.process import BaseProcess

from kernel_expiry import PORT, dig, nft, require_private_netns

from tools.private_api_dns.leased_source import corefile

TABLE = "inet private_api_trial"


def window(tag: str, seconds: int) -> str:
    """Render the armed kernel window and admission sets for one selector tag.

    Window creation completes before issuing the round challenge; only the
    selector changes on admission, and the window is never refreshed for an
    old tag.
    """
    lines = [
        f"add set {TABLE} w_{tag} {{ type inet_service; flags timeout; }}",
        f"add set {TABLE} a_{tag} {{ type inet_service; }}",
        f"add element {TABLE} w_{tag} {{ {PORT} timeout {seconds}s }}",
    ]
    return "\n".join(lines)


def select_rules(tag: str) -> str:
    """Render the reviewed accept-or-drop output chain rules for the tag."""
    lines = [f"flush chain {TABLE} out"]
    for proto in ("udp", "tcp"):
        lines.extend(
            [
                f"add rule {TABLE} out {proto} sport {PORT} {proto} sport @w_{tag} "
                f"{proto} sport @a_{tag} accept",
                f"add rule {TABLE} out {proto} sport {PORT} counter drop",
            ]
        )
    return "\n".join(lines)


def arm(tag: str, seconds: int) -> None:
    """Arm the window and selector rules in one reviewed nft script."""
    nft(window(tag, seconds) + "\n" + select_rules(tag))


def admission(tag: str) -> str:
    """Render the single admission element write for the tag."""
    return f"add element {TABLE} a_{tag} {{ {PORT} }}"


def delayed(request: str, pipe: Connection[str, str]) -> None:
    """Freeze after the exact mutation is prepared, not before a TTL check."""
    pipe.send("ready")
    os.kill(os.getpid(), signal.SIGSTOP)
    nft(request)
    pipe.send("applied")


def check(*, expected: bool) -> None:
    """Assert both wire protocols show the same answer profile."""
    for tcp in (False, True):
        assert dig(PORT, tcp=tcp) == expected


def main() -> None:
    """Run the delayed-admission trial inside the disposable namespace."""
    require_private_netns()
    sp.run(["ip", "link", "set", "lo", "up"], check=True)
    nft(
        f"add table {TABLE}\nadd chain {TABLE} out "
        f"{{ type filter hook output priority filter; policy accept; }}"
    )
    first, second, third = (secrets.token_hex(8) for _ in range(3))
    workers: list[tuple[BaseProcess, Connection[str, str]]] = []
    with tempfile.TemporaryDirectory() as work:
        cfg = Path(work) / "Corefile"
        cfg.write_text(corefile("home", PORT))
        arm(first, 8)
        proc: sp.Popen[bytes] = sp.Popen(["coredns", "-conf", str(cfg)])

        def pause(tag: str) -> tuple[BaseProcess, Connection[str, str]]:
            """Start the frozen delayed-admission worker after the prepared write."""
            ctx: mp.context.SpawnContext = mp.get_context("spawn")
            r, w = ctx.Pipe(duplex=False)
            worker: BaseProcess = ctx.Process(target=delayed, args=(admission(tag), w))
            worker.start()
            w.close()
            workers.append((worker, r))
            assert r.poll(3)
            assert r.recv() == "ready"
            worker_pid = cast("int", worker.pid)
            pid, status = os.waitpid(worker_pid, os.WUNTRACED)
            assert pid == worker_pid
            assert os.WIFSTOPPED(status)
            return worker, r

        def resume(pair: tuple[BaseProcess, Connection[str, str]]) -> None:
            """Continue the paused worker and require its applied receipt."""
            worker, r = pair
            os.kill(cast("int", worker.pid), signal.SIGCONT)
            assert r.poll(4)
            assert r.recv() == "applied"
            worker.join(3)
            assert worker.exitcode == 0

        try:
            time.sleep(0.5)
            check(expected=False)
            old = pause(first)
            time.sleep(8.1)
            resume(old)
            check(expected=False)
            arm(second, 10)
            old = pause(second)
            arm(third, 12)
            resume(old)
            check(expected=False)
            nft(admission(third))
            check(expected=True)
            assert proc.poll() is None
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
