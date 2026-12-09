"""Linux single-grant watchdog for a separate, bounded loopback CoreDNS process."""

import argparse
import ctypes
import math
import os
import select
import signal
import subprocess
import sys
import time

from .lease_clock import boot_elapsed
from .leased_source import corefile
from .shadow import SITES


def start_guard(site, port, deadline):
    # Open our own pidfd before spawn: PID reuse cannot redirect the watch.
    fd = os.pidfd_open(os.getpid())
    try:
        return subprocess.Popen(
            [
                sys.executable,
                "-m",
                "tools.private_api_dns.source_guard",
                site,
                str(port),
                repr(deadline),
                str(fd),
            ],
            pass_fds=(fd,),
        )
    finally:
        os.close(fd)


def guard(site, port, deadline, owner_fd, inner=False):
    if not math.isfinite(deadline) or not 1 < deadline - boot_elapsed() <= 60:
        raise ValueError("INVALID_SOURCE_DEADLINE")
    timer = os.timerfd_create(time.CLOCK_BOOTTIME)
    cfg = os.memfd_create("private-api-trial", 0)
    p = None
    try:
        os.timerfd_settime(timer, flags=os.TFD_TIMER_ABSTIME, initial=deadline - 0.5)
        os.write(cfg, corefile(site, port).encode())
        os.lseek(cfg, 0, os.SEEK_SET)
        poll = select.poll()
        poll.register(timer, select.POLLIN)
        poll.register(owner_fd, select.POLLIN)
        if poll.poll(0):
            raise ValueError("SOURCE_ALREADY_FENCED")
        parent = os.getpid()
        libc = ctypes.CDLL(None)

        def die_with_guard():
            # This dedicated supervisor is single-threaded. Close the parent-death
            # race before exec; a non-privileged CoreDNS preserves PR_SET_PDEATHSIG.
            if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != parent:
                os._exit(125)

        # Both levels arm the original deadline *before* starting a child.
        # If either guard alone is stopped the other still expires the source.
        command = (
            ["coredns", "-conf", f"/proc/self/fd/{cfg}"]
            if inner
            else [
                sys.executable,
                "-m",
                "tools.private_api_dns.source_guard",
                site,
                str(port),
                repr(deadline),
                str(owner_fd),
                "--inner",
            ]
        )
        p = subprocess.Popen(
            command,
            pass_fds=(cfg,) if inner else (owner_fd,),
            preexec_fn=die_with_guard,
        )
        child_fd = os.pidfd_open(p.pid)
        try:
            poll.register(child_fd, select.POLLIN)
            events = dict(poll.poll())
            if (
                child_fd in events
                and timer not in events
                and owner_fd not in events
                and (inner or p.wait() != 0)
            ):
                raise RuntimeError("SOURCE_EXITED_BEFORE_DEADLINE")
        finally:
            os.close(child_fd)
    finally:
        if p is not None:
            p.kill()
            p.wait()
        os.close(timer)
        os.close(cfg)


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("site", choices=SITES)
    a.add_argument("port", type=int)
    a.add_argument("deadline", type=float)
    a.add_argument("owner_fd", type=int)
    a.add_argument("--inner", action="store_true")
    v = a.parse_args()
    guard(v.site, v.port, v.deadline, v.owner_fd, v.inner)
