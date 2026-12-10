"""Home loopback fault rehearsal using actual CoreDNS and a disposable controller."""

import multiprocessing as mp
import os
import signal
import subprocess
from contextlib import suppress
from pathlib import Path
from time import sleep
from typing import TYPE_CHECKING, cast

from tools.private_api_dns.lease_clock import boot_elapsed
from tools.private_api_dns.shadow import NAME
from tools.private_api_dns.source_guard import start_guard

UDP_CHECK_SECONDS = 1.0
TCP_CHECK_SECONDS = 1.0
READY_WAIT_SECONDS = 3.0
STATE_POLL_SECONDS = 0.01
GUARD_WINDOW_SECONDS = 9.0
DRAIN_WAIT_SECONDS = 1.0
BASE_PORT = 25451

if TYPE_CHECKING:
    from collections.abc import Callable
    from multiprocessing.connection import Connection


def owner(ch: "Connection[object, object]", port: int) -> None:
    """Hold the guard child in the spawned worker until its window lapses."""
    real_deadline = boot_elapsed() + GUARD_WINDOW_SECONDS
    p = start_guard("home", port, real_deadline)
    ch.send((p.pid, real_deadline))
    p.wait()


def dig(port: int, *, tcp: bool = False) -> bool:
    """Query the guarded loopback answer once over the chosen transport."""
    r = subprocess.run(
        [
            "dig",
            "@127.0.0.1",
            "-p",
            str(port),
            "+time=1",
            "+tries=1",
            "+short",
            NAME,
            "A",
        ]
        + (["+tcp"] if tcp else []),
        capture_output=True,
        timeout=2,
        check=False,
    )
    return r.stdout.strip() == b"10.250.0.1"


def _pidfd_open(pid: int) -> int:
    """Open the Linux-only pidfd handle through the lazy getattr seam."""
    return cast("Callable[[int], int]", getattr(os, "pidfd_open"))(pid)


def _pidfd_send_signal(pidfd: int, sig: int) -> None:
    """Signal through the pidfd handle using the lazy getattr seam."""
    cast("Callable[[int, int], None]", getattr(signal, "pidfd_send_signal"))(pidfd, sig)


def run(fault: str, port: int) -> None:
    """Rehearse one guard-loss fault and require the old A to disappear."""
    ctx = mp.get_context("spawn")
    parent, child = ctx.Pipe()
    p = ctx.Process(target=owner, args=(child, port))
    p.start()
    child.close()
    stopped_fd: int | None = None
    try:
        assert parent.poll(4)
        g, real_deadline = cast("tuple[int, float]", parent.recv())
        limit = boot_elapsed() + READY_WAIT_SECONDS
        while not dig(port) and boot_elapsed() < limit:
            sleep(0.05)
        assert dig(port)
        assert dig(port, tcp=True)
        if fault == "controller-stop":
            os.kill(cast("int", p.pid), signal.SIGSTOP)
            os.waitpid(cast("int", p.pid), os.WUNTRACED)
            sleep(max(0, real_deadline - boot_elapsed()))
        elif fault in ("outer-stop", "inner-stop"):
            children = Path(f"/proc/{g}/task/{g}/children").read_text().split()
            assert len(children) == 1
            victim = g if fault == "outer-stop" else int(children[0])
            stopped_fd = _pidfd_open(victim)
            _pidfd_send_signal(stopped_fd, signal.SIGSTOP)
            end = boot_elapsed() + UDP_CHECK_SECONDS
            while (
                Path(f"/proc/{victim}/status").read_text().split("State:", 1)[1].strip()[0] != "T"
            ):
                assert boot_elapsed() < end
                sleep(STATE_POLL_SECONDS)
            assert dig(port)
            assert dig(port, tcp=True)
            sleep(max(0, real_deadline - boot_elapsed()))
            # Never resume the stopped guard to make the test pass.
            assert not dig(port)
            assert not dig(port, tcp=True)
        elif fault == "controller-kill":
            p.kill()
            p.join(2)
        else:
            os.kill(g, signal.SIGKILL)
        drain_limit = boot_elapsed() + DRAIN_WAIT_SECONDS
        while dig(port) and boot_elapsed() < drain_limit:
            sleep(0.02)
        assert not dig(port)
        assert not dig(port, tcp=True)
        if fault in ("controller-kill", "guard-kill"):
            assert boot_elapsed() < real_deadline
        print(fault + ": no old A over UDP/TCP", flush=True)
    finally:
        if stopped_fd is not None:
            with suppress(ProcessLookupError):
                _pidfd_send_signal(stopped_fd, signal.SIGKILL)
            os.close(stopped_fd)
        if p.is_alive():
            p.kill()
        p.join(3)
        parent.close()


if __name__ == "__main__":
    for i, fault in enumerate(
        ("controller-stop", "controller-kill", "guard-kill", "outer-stop", "inner-stop")
    ):
        run(fault, BASE_PORT + i)
