"""Race two valid selector batches for one predecessor in a disposable Linux netns."""

import os
import secrets
import signal
import subprocess as sp
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

from kernel_expiry import PORT, dig, nft, require_private_netns
from late_kernel_vote import TABLE, window
from selector_cas import create_marker, marker, switch

from tools.private_api_dns.leased_source import corefile


def cleanup(p):
    if p.poll() is None:
        p.kill()
    p.wait(timeout=3)
    p.stderr.close()


def race(previous, tags):
    batches = [switch(previous, t) for t in tags]
    return race_batches(previous, batches)


def race_batches(previous, batches):
    for batch in batches:
        sp.run(
            ["nft", "--check", "-f", "-"], input=batch, text=True, check=True, timeout=3
        )
    with ExitStack() as stack:
        workers = []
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
            assert pid == p.pid and os.WIFSTOPPED(status)
            p.stdin.write(batch + "\n")
            p.stdin.close()
            workers.append(p)
        os.killpg(workers[0].pid, signal.SIGCONT)
        outcomes = [p.wait(timeout=4) for p in workers]
        assert outcomes.count(0) == 1, outcomes
        i = outcomes.index(0)
        for j, worker in enumerate(workers):
            if j != i:
                assert marker(previous) in worker.stderr.read()
        return i


def main():
    require_private_netns()
    sp.run(["ip", "link", "set", "lo", "up"], check=True)
    previous = secrets.token_hex(8)
    nft(
        f"add table {TABLE}\nadd chain {TABLE} out {{ type filter hook output priority filter; policy accept; }}\n"
        + create_marker(previous)
        + f"\nadd rule {TABLE} out udp sport {PORT} drop\nadd rule {TABLE} out tcp sport {PORT} drop"
    )
    with tempfile.TemporaryDirectory() as work:
        cfg = Path(work) / "Corefile"
        cfg.write_text(corefile("home", PORT))
        p = sp.Popen(["coredns", "-conf", cfg])
        counts = [0, 0]
        try:
            time.sleep(0.5)
            assert not dig(PORT) and not dig(PORT, True)
            for _ in range(12):
                tags = [secrets.token_hex(8) for _ in range(2)]
                nft("\n".join(window(t, 15) for t in tags))
                i = race(previous, tags)
                win, lose = tags[i], tags[1 - i]
                counts[i] += 1
                rules = sp.check_output(
                    ["nft", "list", "chain", *TABLE.split(), "out"], text=True
                )
                assert (
                    rules.count("@w_" + win) == 2
                    and rules.count("@a_" + win) == 2
                    and lose not in rules
                )
                sets = sp.check_output(
                    ["nft", "list", "sets", *TABLE.split()], text=True
                )
                assert (
                    marker(win) in sets
                    and marker(lose) not in sets
                    and marker(previous) not in sets
                )
                for tag, expected in [(win, True), (lose, False)]:
                    # Both prearmed window sets exist: only the winner's bit may be set.
                    result = sp.check_output(
                        ["nft", "list", "set", *TABLE.split(), "a_" + tag], text=True
                    )
                    assert ("elements = { " + str(PORT) + " }" in result) == expected
                assert dig(PORT) and dig(PORT, True)
                previous = win
            print(
                f"12 races: one committed batch each, loser had no partial effects; wins by launch position: {counts}",
                flush=True,
            )
        finally:
            p.terminate()
            p.wait(timeout=4)


if __name__ == "__main__":
    main()
