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
from typing import TYPE_CHECKING, cast

from .lease_clock import boot_elapsed
from .leased_source import corefile
from .shadow import SITES

GUARD_SECONDS = 60

if TYPE_CHECKING:
    from collections.abc import Callable

# Linux-only syscall surface: typeshed does not expose it on the platform
# used for checking and the darwin CI host lacks it entirely, so every seam
# resolves the attribute lazily inside the guarded helper instead of at
# import time. The runtime calls stay identical on the Linux target.
DEFER_TIMER_SECONDS = 0.5


def _pidfd_open(pid: int) -> int:
    return cast("Callable[[int], int]", getattr(os, "pidfd_open"))(pid)


def _timerfd_settime(fd: int, *, flags: int, initial: float) -> None:
    cast("Callable[[int, int, float], object]", getattr(os, "timerfd_settime"))(fd, flags, initial)


def _boottime_clock() -> int:
    return cast("int", getattr(time, "CLOCK_BOOTTIME"))


def _tfd_timer_abstime() -> int:
    return cast("int", getattr(os, "TFD_TIMER_ABSTIME"))


def _timerfd_create(clock_id: int) -> int:
    return cast("Callable[[int], int]", getattr(os, "timerfd_create"))(clock_id)


def _memfd_create(name: str, flags: int) -> int:
    return cast("Callable[[str, int], int]", getattr(os, "memfd_create"))(name, flags)


def start_guard(site: str, port: int, deadline: float) -> "subprocess.Popen[bytes]":
    """Open our own pidfd before spawn: PID reuse cannot redirect the watch."""
    fd = _pidfd_open(os.getpid())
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


def guard(site: str, port: int, deadline: float, owner_fd: int, inner: bool = False) -> None:
    """Watch one bounded source until its lease deadline on both guard levels."""
    if not math.isfinite(deadline) or not 1 < deadline - boot_elapsed() <= GUARD_SECONDS:
        msg = "INVALID_SOURCE_DEADLINE"
        raise ValueError(msg)
    timer = _timerfd_create(_boottime_clock())
    cfg = _memfd_create("private-api-trial", 0)
    p: subprocess.Popen[bytes] | None = None
    try:
        _timerfd_settime(timer, flags=_tfd_timer_abstime(), initial=deadline - DEFER_TIMER_SECONDS)
        os.write(cfg, corefile(site, port).encode())
        os.lseek(cfg, 0, os.SEEK_SET)
        poll = select.poll()
        poll.register(timer, select.POLLIN)
        poll.register(owner_fd, select.POLLIN)
        if poll.poll(0):
            msg = "SOURCE_ALREADY_FENCED"
            raise ValueError(msg)
        parent = os.getpid()
        libc = ctypes.CDLL(None)

        def die_with_guard() -> None:
            # This dedicated supervisor is single-threaded. Close the parent-death
            # race before exec; a non-privileged CoreDNS preserves PR_SET_PDEATHSIG.
            if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != parent:
                os._exit(125)

        # Both levels arm the original deadline *before* starting a child.
        # If either guard alone is stopped the other still expires the source.
        command: list[str] = (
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
        child_fd = _pidfd_open(p.pid)
        try:
            poll.register(child_fd, select.POLLIN)
            events: dict[int, int] = dict(poll.poll())
            if (
                child_fd in events
                and timer not in events
                and owner_fd not in events
                and (inner or p.wait() != 0)
            ):
                msg2 = "SOURCE_EXITED_BEFORE_DEADLINE"
                raise RuntimeError(msg2)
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
