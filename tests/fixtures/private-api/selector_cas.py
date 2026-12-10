"""One-shot predecessor compare-and-swap for the isolated nft selector trial."""

import os
import re
import signal
import subprocess as sp
from contextlib import contextmanager

from late_kernel_vote import TABLE, admission, select_rules


def marker(tag):
    if not re.fullmatch("[a-f0-9]{16}", tag):
        raise ValueError("INVALID_SELECTOR_TOKEN")
    return "owner_" + tag


def create_marker(tag):
    return f"create set {TABLE} {marker(tag)} {{ type inet_service; }}"


def switch(previous, target):
    if previous == target:
        raise ValueError("SELECTOR_TOKEN_REUSE")
    return "\n".join(
        (
            f"delete set {TABLE} {marker(previous)}",
            create_marker(target),
            admission(target),
            select_rules(target),
        )
    )


@contextmanager
def held_transaction(script):
    # Capture the entire prepared mutation before a concurrent commit. No rebuild
    # or retry on resume. This child retains its real namespace nft permissions.
    p = sp.Popen(
        ["sh", "-c", "kill -STOP $$; exec nft -f -"],
        stdin=sp.PIPE,
        stdout=sp.DEVNULL,
        stderr=sp.PIPE,
        text=True,
    )
    try:
        pid, status = os.waitpid(p.pid, os.WUNTRACED)
        assert pid == p.pid and os.WIFSTOPPED(status)
        p.stdin.write(script + "\n")
        p.stdin.close()
        yield p
    finally:
        if p.poll() is None:
            p.kill()
        p.wait(timeout=3)
        p.stderr.close()


def reject_stale(p, predecessor):
    os.kill(p.pid, signal.SIGCONT)
    if p.wait(timeout=3) == 0 or marker(predecessor) not in p.stderr.read():
        raise RuntimeError("STALE_SELECTOR_NOT_FENCED")
