"""Observe glibc resolver tuple reuse and retries across an isolated DNS handoff."""

import argparse
import re
import secrets
import subprocess as sp
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from typing import IO, cast

from address_selector_race import ENDS, select
from kernel_expiry import PORT, nft, require_private_netns
from late_kernel_vote import TABLE, window
from selector_cas import create_marker

from tools.private_api_dns.leased_source import corefile
from tools.private_api_dns.shadow import SITES

RECOVERY_WINDOW_SECONDS = 40
CLIENT_WAKEUP_SECONDS = 0.5
ATTEMPTS_PER_WINDOW = 3
STOP_WAIT_SECONDS = 3
GO_CLIENT_PORT = 53


def main(*, go: bool) -> None:
    """Rehearse resolver tuple reuse and retries across the isolated DNS handoff.

    The Go client gets a private mount view for its resolv.conf only —
    no host file writes.
    """
    require_private_netns()
    sp.run(["ip", "link", "set", "lo", "up"], check=True)
    prev = secrets.token_hex(8)
    seed_rules = (
        f"add table {TABLE}\n"
        f"add chain {TABLE} route {{ type nat hook output priority dstnat; policy accept; }}\n"
        f"add chain {TABLE} out {{ type filter hook output priority filter; policy accept; }}\n"
        + create_marker(prev)
        + f"\nadd rule {TABLE} out udp sport {PORT} drop\n"
        + f"add rule {TABLE} out tcp sport {PORT} drop"
    )
    nft(seed_rules)
    with tempfile.TemporaryDirectory() as work, ExitStack() as stack:
        logs: dict[str, Path] = {}
        clients: dict[str, sp.Popen[str]] = {}

        def stop(process: "sp.Popen[bytes] | sp.Popen[str]") -> None:
            """Take one rehearsal daemon down before the next generation."""
            process.terminate()
            process.wait(timeout=STOP_WAIT_SECONDS)

        for site, ip in ENDS.items():
            cfg = Path(work) / site
            cfg.write_text(
                corefile(site, PORT).replace(
                    "bind 127.0.0.1", f'bind {ip}\n log . "SRC={{port}} {{type}} END"'
                )
            )
            logs[site] = cfg.with_suffix(".log")
            out = stack.enter_context(logs[site].open("w"))
            daemon = sp.Popen(["coredns", "-conf", cfg], stdout=out, stderr=out)
            stack.callback(stop, daemon)
        if go:
            resolv = Path(work) / "resolv.conf"
            resolv.write_text("nameserver 127.0.0.1\noptions timeout:1 attempts:2\n")
            commands = {
                mode: [
                    "bwrap",
                    "--die-with-parent",
                    "--ro-bind",
                    "/",
                    "/",
                    "--tmpfs",
                    "/etc",
                    "--ro-bind",
                    str(resolv),
                    "/etc/resolv.conf",
                    "--",
                    str(Path("./go_lookup").resolve()),
                    mode,
                ]
                for mode in ("ip4", "host")
            }
        else:
            commands = {mode: ["./glibc_lookup", mode] for mode in ("ordinary", "stayopen")}
        for mode, command in commands.items():
            client = sp.Popen(command, stdin=sp.PIPE, stdout=sp.PIPE, text=True)
            stack.callback(stop, client)
            clients[mode] = client
        time.sleep(CLIENT_WAKEUP_SECONDS)

        def lookup(mode: str) -> "tuple[str, list[tuple[str, int, str]]]":
            """Run one client round and parse the fresh log tail for the resolved tuple."""
            offsets = {s: log.stat().st_size for s, log in logs.items()}
            client = clients[mode]
            stdin = cast("IO[str]", client.stdin)
            stdout = cast("IO[str]", client.stdout)
            start = time.monotonic()
            stdin.write("query\n")
            stdin.flush()
            result = stdout.readline().strip()
            elapsed = time.monotonic() - start
            time.sleep(0.1)
            paths = [
                (s, int(port), typ.decode())
                for s, path in logs.items()
                for port, typ in re.findall(
                    rb"SRC=(\d+) (A|AAAA) END", path.read_bytes()[offsets[s] :]
                )
            ]
            assert paths, (result, mode)
            print(mode, result, round(elapsed, 2), "seconds", paths, flush=True)
            return result, paths

        for epoch, site in enumerate(("home", "moscow", "home"), 1):
            tag = secrets.token_hex(8)
            nft(
                window(tag, RECOVERY_WINDOW_SECONDS)
                + "\n"
                + select(prev, tag, site, epoch, client_port=GO_CLIENT_PORT if go else PORT)
            )
            prev = tag
            for mode in clients:
                for attempt in range(ATTEMPTS_PER_WINDOW):
                    result, paths = lookup(mode)
                    if result == SITES[site]:
                        if go:
                            assert attempt == 0
                            assert {s for s, _, _ in paths} == {site}
                            assert sorted(t for _, _, t in paths) == (
                                ["A", "AAAA"] if mode == "host" else ["A"]
                            )
                        break
                    assert result == "no-answer"
                else:
                    unrecovered = "RESOLVER_DID_NOT_RECOVER_WITHIN_THREE_CALLS"
                    raise RuntimeError(unrecovered)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--go", action="store_true")
    parsed = parser.parse_args()
    main(go=parsed.go)
