"""Check real Go HTTP connection reuse separately from fresh DNS resolution."""

import argparse
import json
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
from tools.private_api_dns.shadow import NAME, SITES

DEADLINE_MIN_SECONDS = 3.5
DEADLINE_MAX_SECONDS = 6
FINAL_EPOCH = 3


def main(*, blackhole: bool = False, watch: bool = False) -> None:
    """Run the pooled transport vs fresh DNS paths in the disposable netns."""
    require_private_netns()
    sp.run(["ip", "link", "set", "lo", "up"], check=True)
    prev = secrets.token_hex(8)
    nft(
        f"add table {TABLE}\n"
        f"add chain {TABLE} route {{ type nat hook output priority dstnat; policy accept; }}\n"
        f"add chain {TABLE} out {{ type filter hook output priority filter; policy accept; }}\n"
        + create_marker(prev)
    )
    with tempfile.TemporaryDirectory() as work, ExitStack() as stack:
        d = Path(work)
        ca = d / "crt"
        key = d / "key"
        sp.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:prime256v1",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=private-api-pool-trial",
                "-addext",
                f"subjectAltName=DNS:{NAME}",
                "-keyout",
                key,
                "-out",
                ca,
            ],
            check=True,
            capture_output=True,
        )
        clients: dict[str, sp.Popen[str]] = {}
        servers: dict[str, sp.Popen[bytes]] = {}
        logs: dict[str, Path] = {}
        resolv = d / "resolv.conf"
        resolv.write_text("nameserver 127.0.0.1\noptions timeout:1 attempts:2\n")

        def stop(p: "sp.Popen[bytes] | sp.Popen[str]") -> None:
            """Stop one fixture child and drain its wait status."""
            if p.poll() is None:
                p.terminate()
            p.wait(timeout=3)

        def server(site: str) -> None:
            """Start one synthetic responder for the site's private endpoint."""
            p = sp.Popen(["./go_http_pool", "serve", site, ca, key])
            stack.callback(stop, p)
            servers[site] = p

        for site, ip in ENDS.items():
            sp.run(["ip", "addr", "add", SITES[site] + "/32", "dev", "lo"], check=True)
            server(site)
            cfg = d / site
            cfg.write_text(
                corefile(site, PORT).replace(
                    "bind 127.0.0.1", f'bind {ip}\n log . "LOOKUP {{type}} END"'
                )
            )
            logs[site] = cfg.with_suffix(".log")
            out = stack.enter_context(logs[site].open("w"))
            p = sp.Popen(["coredns", "-conf", cfg], stdout=out, stderr=out)
            stack.callback(stop, p)
        for mode in ("h1", "h2"):
            client = sp.Popen(
                [
                    "bwrap",
                    "--die-with-parent",
                    "--ro-bind",
                    "/",
                    "/",
                    "--tmpfs",
                    "/etc",
                    "--ro-bind",
                    resolv,
                    "/etc/resolv.conf",
                    "--",
                    str(Path("go_http_pool").resolve()),
                    mode,
                    ca,
                ],
                stdin=sp.PIPE,
                stdout=sp.PIPE,
                text=True,
            )
            stack.callback(stop, client)
            clients[mode] = client

        def request(site: str, *, reuse: bool) -> None:
            """Sample both transports through the current pool selection."""
            for mode, p in clients.items():
                assert p.stdin is not None
                assert p.stdout is not None
                offsets = {s: log.stat().st_size for s, log in logs.items()}
                p.stdin.write("get\n")
                p.stdin.flush()
                r = json.loads(p.stdout.readline())
                assert r == {
                    "site": site,
                    "proto": int(mode[1]),
                    "reused": reuse,
                    "dns": int(not reuse),
                    "tls": int(not reuse),
                }, r
                time.sleep(0.05)
                seen = {
                    s for s, log in logs.items() if b"LOOKUP " in log.read_bytes()[offsets[s] :]
                }
                assert seen == (set() if reuse else {site}), seen
            print(
                ("reused TLS without DNS: " if reuse else "fresh DNS and verified TLS: ")
                + site
                + " (HTTP/1.1 and HTTP/2)",
                flush=True,
            )

        def blocked_handoff(old: str, site: str) -> None:
            """Blackhole the old API path and prove the pool cannot reconnect.

            Both synthetic responders stay alive; packets are discarded in both
            directions on the old API path, not DNS or the new endpoint.
            """
            nft(
                f"add chain {TABLE} loss "
                "{ type filter hook output priority -5; policy accept; }\n"
                f"add rule {TABLE} loss ip daddr {SITES[old]} tcp dport 16443 "
                "counter drop\n"
                f"add rule {TABLE} loss ip saddr {SITES[old]} tcp sport 16443 "
                "counter drop"
            )
            for mode, p in clients.items():

                def get() -> tuple[dict[str, object], float, set[str]]:
                    assert p.stdin is not None
                    assert p.stdout is not None
                    off = {s: log.stat().st_size for s, log in logs.items()}
                    start = time.monotonic()
                    p.stdin.write("get\n")
                    p.stdin.flush()
                    r = json.loads(p.stdout.readline())
                    elapsed = time.monotonic() - start
                    time.sleep(0.05)
                    seen = {
                        s for s, log in logs.items() if b"LOOKUP " in log.read_bytes()[off[s] :]
                    }
                    return r, elapsed, seen

                timeout: dict[str, object] = {
                    "error": "deadline",
                    "reused": True,
                    "dns": 0,
                    "tls": 0,
                }
                ok: dict[str, object] = {
                    "site": site,
                    "proto": int(mode[1]),
                    "reused": False,
                    "dns": 1,
                    "tls": 1,
                }

                def command(cmd: str, expected: str) -> None:
                    """Send one interactive control command to the pooled client."""
                    assert p.stdin is not None
                    assert p.stdout is not None
                    p.stdin.write(cmd + "\n")
                    p.stdin.flush()
                    assert p.stdout.readline().strip() == expected

                r, elapsed, seen = get()
                assert r == timeout, (r, elapsed, seen)
                assert not seen, seen
                assert DEADLINE_MIN_SECONDS <= elapsed < DEADLINE_MAX_SECONDS
                print(
                    mode,
                    old,
                    "pooled GET hit deadline after",
                    round(elapsed, 2),
                    "s",
                    flush=True,
                )
                if watch and mode == "h2":
                    command("close-idle", "closed-idle")
                    r, elapsed, seen = get()
                    assert r == timeout, (r, elapsed, seen)
                    assert not seen, seen
                    assert DEADLINE_MIN_SECONDS <= elapsed < DEADLINE_MAX_SECONDS
                    print(
                        "h2 idle-only close with open stream did not recover GET",
                        flush=True,
                    )
                    command("cancel-watch", "watch canceled")
                    command("close-idle", "closed-idle")
                r, elapsed, seen = get()
                if watch and mode == "h2" and r == timeout:
                    assert not seen
                    assert DEADLINE_MIN_SECONDS <= elapsed < DEADLINE_MAX_SECONDS
                    print(
                        "canceled stream + idle close still reused old path; "
                        "isolating a fresh transport",
                        flush=True,
                    )
                    command("new-pool", "new pool")
                    r, elapsed, seen = get()
                if r == timeout and not watch:
                    assert not seen
                    assert DEADLINE_MIN_SECONDS <= elapsed < DEADLINE_MAX_SECONDS
                    print(
                        mode,
                        "next GET also timed out; closing only idle fixture connections",
                        flush=True,
                    )
                    assert p.stdin is not None
                    assert p.stdout is not None
                    p.stdin.write("close-idle\n")
                    p.stdin.flush()
                    assert p.stdout.readline().strip() == "closed-idle"
                    r, elapsed, seen = get()
                assert r == ok, (r, seen)
                assert seen == {site}, seen
                print(mode, "fresh DNS + verified TLS reached", site, flush=True)
            chain = sp.check_output(["nft", "list", "chain", *TABLE.split(), "loss"], text=True)
            assert re.search(r"counter packets [1-9]\d* bytes", chain)
            assert all(p.poll() is None for p in servers.values())
            nft(f"flush chain {TABLE} loss\ndelete chain {TABLE} loss")

        time.sleep(0.5)
        for epoch, site in enumerate(("home", "moscow", "home"), 1):
            tag = secrets.token_hex(8)
            nft(window(tag, 30) + "\n" + select(prev, tag, site, epoch, client_port=53))
            prev = tag
            if epoch > 1:
                before = "home" if site == "moscow" else "moscow"
                request(before, reuse=True)
                if watch:
                    h2 = clients["h2"]
                    assert h2.stdin is not None
                    assert h2.stdout is not None
                    h2.stdin.write("watch\n")
                    h2.stdin.flush()
                    assert h2.stdout.readline().strip() == "watch " + before
                if blackhole or watch:
                    blocked_handoff(before, site)
                    continue
                stop(servers[before])
                time.sleep(0.4)
                if epoch == FINAL_EPOCH:
                    server(site)
                    time.sleep(0.4)
            request(site, reuse=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--blackhole", action="store_true")
    parser.add_argument("--watch", action="store_true")
    args = parser.parse_args()
    main(blackhole=args.blackhole, watch=args.watch)
