"""Observe glibc resolver tuple reuse and retries across an isolated DNS handoff."""

import argparse
import re
import secrets
import subprocess as sp
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

from address_selector_race import ENDS, select
from kernel_expiry import PORT, nft, require_private_netns
from late_kernel_vote import TABLE, window
from selector_cas import create_marker

from tools.private_api_dns.leased_source import corefile
from tools.private_api_dns.shadow import SITES


def main(go=False):
    require_private_netns()
    sp.run(["ip", "link", "set", "lo", "up"], check=True)
    prev = secrets.token_hex(8)
    nft(
        f"add table {TABLE}\nadd chain {TABLE} route {{ type nat hook output priority dstnat; policy accept; }}\nadd chain {TABLE} out {{ type filter hook output priority filter; policy accept; }}\n"
        + create_marker(prev)
        + f"\nadd rule {TABLE} out udp sport {PORT} drop\nadd rule {TABLE} out tcp sport {PORT} drop"
    )
    with tempfile.TemporaryDirectory() as work, ExitStack() as stack:
        logs = {}
        clients = {}

        def stop(p):
            p.terminate()
            p.wait(timeout=3)

        for site, ip in ENDS.items():
            cfg = Path(work) / site
            cfg.write_text(
                corefile(site, PORT).replace(
                    "bind 127.0.0.1", f'bind {ip}\n log . "SRC={{port}} {{type}} END"'
                )
            )
            logs[site] = cfg.with_suffix(".log")
            out = stack.enter_context(logs[site].open("w"))
            p = sp.Popen(["coredns", "-conf", cfg], stdout=out, stderr=out)
            stack.callback(stop, p)
        if go:
            # A private mount view for just the static Go clients; no host file writes.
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
            commands = {
                mode: ["./glibc_lookup", mode] for mode in ("ordinary", "stayopen")
            }
        for mode, command in commands.items():
            p = sp.Popen(command, stdin=sp.PIPE, stdout=sp.PIPE, text=True)
            stack.callback(stop, p)
            clients[mode] = p
        time.sleep(0.5)

        def lookup(mode):
            offsets = {s: p.stat().st_size for s, p in logs.items()}
            p = clients[mode]
            start = time.monotonic()
            p.stdin.write("query\n")
            p.stdin.flush()
            result = p.stdout.readline().strip()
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
                window(tag, 40)
                + "\n"
                + select(prev, tag, site, epoch, client_port=53 if go else PORT)
            )
            prev = tag
            for mode in clients:
                for attempt in range(3):
                    result, paths = lookup(mode)
                    if result == SITES[site]:
                        if go:
                            assert attempt == 0 and {s for s, _, _ in paths} == {site}
                            assert sorted(t for _, _, t in paths) == (
                                ["A", "AAAA"] if mode == "host" else ["A"]
                            )
                        break
                    assert result == "no-answer"
                else:
                    raise RuntimeError("RESOLVER_DID_NOT_RECOVER_WITHIN_THREE_CALLS")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--go", action="store_true")
    main(parser.parse_args().go)
