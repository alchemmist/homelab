"""One-shot predecessor compare-and-swap for the isolated nft selector trial."""

import os
import re
import signal
import subprocess as sp
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, cast

from late_kernel_vote import TABLE, admission, select_rules

if TYPE_CHECKING:
    import io

TOKEN_HEX = 16


def marker(tag: str) -> str:
    """Validate the one-shot selector token and render its nft set name."""
    if not re.fullmatch("[a-f0-9]{" + str(TOKEN_HEX) + "}", tag):
        msg = "INVALID_SELECTOR_TOKEN"
        raise ValueError(msg)
    return "owner_" + tag


def create_marker(tag: str) -> str:
    """Render the nft create line for one selector marker set."""
    return f"create set {TABLE} {marker(tag)} {{ type inet_service; }}"


def switch(previous: str, target: str) -> str:
    """Render the reviewed predecessor compare-and-swap nft script."""
    if previous == target:
        msg = "SELECTOR_TOKEN_REUSE"
        raise ValueError(msg)
    return "\n".join(
        (
            f"delete set {TABLE} {marker(previous)}",
            create_marker(target),
            admission(target),
            select_rules(target),
        )
    )


@contextmanager
def held_transaction(script: str) -> Iterator[sp.Popen[str]]:
    """Capture the entire prepared mutation before a concurrent commit."""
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
        assert pid == p.pid
        assert os.WIFSTOPPED(status)
        stdin = cast("io.TextIOWrapper", p.stdin)
        stdin.write(script + "\n")
        stdin.close()
        yield p
    finally:
        if p.poll() is None:
            p.kill()
        p.wait(timeout=3)
        cast("io.TextIOWrapper", p.stderr).close()


def reject_stale(p: sp.Popen[str], predecessor: str) -> None:
    """Fence a stale held transaction once the compare-and-swap lost the race."""
    os.kill(p.pid, signal.SIGCONT)
    if (
        p.wait(timeout=3) == 0
        or marker(predecessor) not in cast("io.TextIOWrapper", p.stderr).read()
    ):
        msg = "STALE_SELECTOR_NOT_FENCED"
        raise RuntimeError(msg)
