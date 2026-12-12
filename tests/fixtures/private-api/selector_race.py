"""Race two valid selector batches for one predecessor in a disposable Linux netns."""

import os
import secrets
import signal
import subprocess as sp
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from typing import IO, cast

from kernel_expiry import PORT, dig, nft, require_private_netns
from late_kernel_vote import TABLE, window
from selector_cas import create_marker, marker, switch

from tools.private_api_dns.leased_source import corefile

MARK_HITS = 2


def cleanup(p: sp.Popen[str]) -> None:
    """Kill a stopped dispenser child and drain its diagnostic pipe."""
    if p.poll() is None:
        p.kill()
    p.wait(timeout=3)
    cast("IO[str]", p.stderr).close()


def race(previous: str, tags: "list[str]") -> int:
    """Render both switch batches and race them for one predecessor."""
    batches = [switch(previous, t) for t in tags]
    return race_batches(previous, batches)


def race_batches(previous: str, batches: "list[str]") -> int:
    """Race pre-checked batches through stopped dispensers; one commit wins.

    Both prearmed window sets exist afterwards: only the winner's bit may
    be set in them.
    """
    for batch in batches:
        sp.run(["nft", "--check", "-f", "-"], input=batch, text=True, check=True, timeout=3)
    with ExitStack() as stack:
        workers: list[sp.Popen[str]] = []
        for batch in batches:
            p = sp.Popen(
                ["sh", "-c", "kill -STOP $$; exec nft -f -"],
                process_group=workers[0].pid if workers else 0,
                stdin=sp.PIPE,
                stdout=sp.DEVNULL,
                stderr=sp.PIPE,
                text=True,
            )
            stack.callback(cleanup, p)
            pid, status = os.waitpid(p.pid, os.WUNTRACED)
            assert pid == p.pid
            assert os.WIFSTOPPED(status)
            stdin = cast("IO[str]", p.stdin)
            stdin.write(batch + "\n")
            stdin.close()
            workers.append(p)
        os.killpg(workers[0].pid, signal.SIGCONT)
        outcomes = [p.wait(timeout=4) for p in workers]
        assert outcomes.count(0) == 1, outcomes
        i = outcomes.index(0)
        for j, worker in enumerate(workers):
            if j != i:
                assert marker(previous) in cast("IO[str]", worker.stderr).read()
        return i


def main() -> None:
    """Run twelve selector batch races in the disposable namespace."""
    require_private_netns()
    sp.run(["ip", "link", "set", "lo", "up"], check=True)
    previous = secrets.token_hex(8)
    nft(
        f"add table {TABLE}\n"
        f"add chain {TABLE} out {{ type filter hook output priority filter; policy accept; }}\n"
        + create_marker(previous)
        + f"\nadd rule {TABLE} out udp sport {PORT} drop\n"
        f"add rule {TABLE} out tcp sport {PORT} drop"
    )
    with tempfile.TemporaryDirectory() as work:
        cfg = Path(work) / "Corefile"
        cfg.write_text(corefile("home", PORT))
        p = sp.Popen(["coredns", "-conf", cfg])
        counts = [0, 0]
        try:
            time.sleep(0.5)
            assert not dig(PORT)
            assert not dig(PORT, tcp=True)
            for _ in range(12):
                tags = [secrets.token_hex(8) for _ in range(2)]
                nft("\n".join(window(t, 15) for t in tags))
                i = race(previous, tags)
                win, lose = tags[i], tags[1 - i]
                counts[i] += 1
                rules = sp.check_output(["nft", "list", "chain", *TABLE.split(), "out"], text=True)
                assert rules.count("@w_" + win) == MARK_HITS
                assert rules.count("@a_" + win) == MARK_HITS
                assert lose not in rules
                sets = sp.check_output(["nft", "list", "sets", *TABLE.split()], text=True)
                assert marker(win) in sets
                assert marker(lose) not in sets
                assert marker(previous) not in sets
                for tag, expected in ((win, True), (lose, False)):
                    result = sp.check_output(
                        ["nft", "list", "set", *TABLE.split(), "a_" + tag], text=True
                    )
                    assert ("elements = { " + str(PORT) + " }" in result) == expected
                assert dig(PORT)
                assert dig(PORT, tcp=True)
                previous = win
            print(
                "12 races: one committed batch each, loser had no partial effects; "
                f"wins by launch position: {counts}",
                flush=True,
            )
        finally:
            p.terminate()
            p.wait(timeout=4)


if __name__ == "__main__":
    main()
