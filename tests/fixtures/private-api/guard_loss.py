"""Home loopback fault rehearsal using actual CoreDNS and a disposable controller."""

import multiprocessing as mp
import os
from pathlib import Path
import signal
import subprocess
import time

from tools.private_api_dns.source_guard import start_guard
from tools.private_api_dns.lease_clock import boot_elapsed
from tools.private_api_dns.shadow import NAME


def owner(ch, port):
    deadline = boot_elapsed() + 9
    p = start_guard("home", port, deadline)
    ch.send((p.pid, deadline))
    p.wait()


def dig(port, tcp=False):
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
    )
    return r.stdout.strip() == b"10.250.0.1"


def run(fault, port):
    ctx = mp.get_context("spawn")
    parent, child = ctx.Pipe()
    p = ctx.Process(target=owner, args=(child, port))
    p.start()
    child.close()
    stopped_fd = None
    try:
        assert parent.poll(4)
        g, deadline = parent.recv()
        limit = boot_elapsed() + 3
        while not dig(port) and boot_elapsed() < limit:
            time.sleep(0.05)
        assert dig(port) and dig(port, True)
        if fault == "controller-stop":
            os.kill(p.pid, signal.SIGSTOP)
            os.waitpid(p.pid, os.WUNTRACED)
            time.sleep(max(0, deadline - boot_elapsed()))
        elif fault in ("outer-stop", "inner-stop"):
            children = Path(f"/proc/{g}/task/{g}/children").read_text().split()
            assert len(children) == 1
            victim = g if fault == "outer-stop" else int(children[0])
            stopped_fd = os.pidfd_open(victim)
            signal.pidfd_send_signal(stopped_fd, signal.SIGSTOP)
            end = boot_elapsed() + 1
            while (
                Path(f"/proc/{victim}/status")
                .read_text()
                .split("State:", 1)[1]
                .strip()[0]
                != "T"
            ):
                assert boot_elapsed() < end
                time.sleep(0.01)
            assert dig(port) and dig(port, True)
            time.sleep(max(0, deadline - boot_elapsed()))
            # Never resume the stopped guard to make the test pass.
            assert not dig(port) and not dig(port, True)
        elif fault == "controller-kill":
            p.kill()
            p.join(2)
        else:
            os.kill(g, signal.SIGKILL)
        limit = boot_elapsed() + 1
        while dig(port) and boot_elapsed() < limit:
            time.sleep(0.02)
        assert not dig(port) and not dig(port, True)
        if fault in ("controller-kill", "guard-kill"):
            assert boot_elapsed() < deadline
        print(fault + ": no old A over UDP/TCP", flush=True)
    finally:
        if stopped_fd is not None:
            try:
                signal.pidfd_send_signal(stopped_fd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(stopped_fd)
        if p.is_alive():
            p.kill()
        p.join(3)
        parent.close()


if __name__ == "__main__":
    for i, fault in enumerate(
        ("controller-stop", "controller-kill", "guard-kill", "outer-stop", "inner-stop")
    ):
        run(fault, 25451 + i)
