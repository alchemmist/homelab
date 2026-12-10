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


def main(blackhole=False, watch=False):
    require_private_netns()
    sp.run(["ip", "link", "set", "lo", "up"], check=True)
    prev = secrets.token_hex(8)
    nft(
        f"add table {TABLE}\nadd chain {TABLE} route {{ type nat hook output priority dstnat; policy accept; }}\nadd chain {TABLE} out {{ type filter hook output priority filter; policy accept; }}\n"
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
        clients = {}
        servers = {}
        logs = {}
        resolv = d / "resolv.conf"
        resolv.write_text("nameserver 127.0.0.1\noptions timeout:1 attempts:2\n")

        def stop(p):
            if p.poll() is None:
                p.terminate()
            p.wait(timeout=3)

        def server(site):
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
            p = sp.Popen(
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
            stack.callback(stop, p)
            clients[mode] = p

        def request(site, reuse):
            for mode, p in clients.items():
                offsets = {s: l.stat().st_size for s, l in logs.items()}
                p.stdin.write("get\n")
                p.stdin.flush()
                r = json.loads(p.stdout.readline())
                assert r == dict(
                    site=site,
                    proto=int(mode[1]),
                    reused=reuse,
                    dns=int(not reuse),
                    tls=int(not reuse),
                ), r
                time.sleep(0.05)
                seen = {
                    s
                    for s, l in logs.items()
                    if b"LOOKUP " in l.read_bytes()[offsets[s] :]
                }
                assert seen == (set() if reuse else {site}), seen
            print(
                (
                    "reused TLS without DNS: "
                    if reuse
                    else "fresh DNS and verified TLS: "
                )
                + site
                + " (HTTP/1.1 and HTTP/2)",
                flush=True,
            )

        def blocked_handoff(old, site):
            # Both synthetic responders stay alive. Silently discard packets in
            # both directions on the old API path, not DNS or the new endpoint.
            nft(
                f"add chain {TABLE} loss {{ type filter hook output priority -5; policy accept; }}\nadd rule {TABLE} loss ip daddr {SITES[old]} tcp dport 16443 counter drop\nadd rule {TABLE} loss ip saddr {SITES[old]} tcp sport 16443 counter drop"
            )
            for mode, p in clients.items():

                def get():
                    off = {s: l.stat().st_size for s, l in logs.items()}
                    start = time.monotonic()
                    p.stdin.write("get\n")
                    p.stdin.flush()
                    r = json.loads(p.stdout.readline())
                    elapsed = time.monotonic() - start
                    time.sleep(0.05)
                    seen = {
                        s
                        for s, l in logs.items()
                        if b"LOOKUP " in l.read_bytes()[off[s] :]
                    }
                    return r, elapsed, seen

                timeout = dict(error="deadline", reused=True, dns=0, tls=0)
                ok = dict(site=site, proto=int(mode[1]), reused=False, dns=1, tls=1)
                r, elapsed, seen = get()
                assert r == timeout and not seen and 3.5 <= elapsed < 6, (
                    r,
                    elapsed,
                    seen,
                )
                print(
                    mode,
                    old,
                    "pooled GET hit deadline after",
                    round(elapsed, 2),
                    "s",
                    flush=True,
                )
                if watch and mode == "h2":

                    def command(cmd, expected):
                        p.stdin.write(cmd + "\n")
                        p.stdin.flush()
                        assert p.stdout.readline().strip() == expected

                    command("close-idle", "closed-idle")
                    r, elapsed, seen = get()
                    assert r == timeout and not seen and 3.5 <= elapsed < 6, (
                        r,
                        elapsed,
                        seen,
                    )
                    print(
                        "h2 idle-only close with open stream did not recover GET",
                        flush=True,
                    )
                    command("cancel-watch", "watch canceled")
                    command("close-idle", "closed-idle")
                r, elapsed, seen = get()
                if watch and mode == "h2" and r == timeout:
                    assert not seen and 3.5 <= elapsed < 6
                    print(
                        "canceled stream + idle close still reused old path; isolating a fresh transport",
                        flush=True,
                    )
                    command("new-pool", "new pool")
                    r, elapsed, seen = get()
                if r == timeout and not watch:
                    assert not seen and 3.5 <= elapsed < 6
                    print(
                        mode,
                        "next GET also timed out; closing only idle fixture connections",
                        flush=True,
                    )
                    p.stdin.write("close-idle\n")
                    p.stdin.flush()
                    assert p.stdout.readline().strip() == "closed-idle"
                    r, elapsed, seen = get()
                assert r == ok and seen == {site}, (r, seen)
                print(mode, "fresh DNS + verified TLS reached", site, flush=True)
            chain = sp.check_output(
                ["nft", "list", "chain", *TABLE.split(), "loss"], text=True
            )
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
                request(before, True)
                if watch:
                    p = clients["h2"]
                    p.stdin.write("watch\n")
                    p.stdin.flush()
                    assert p.stdout.readline().strip() == "watch " + before
                if blackhole or watch:
                    blocked_handoff(before, site)
                    continue
                stop(servers[before])
                time.sleep(0.4)
                if epoch == 3:
                    server(site)
                    time.sleep(0.4)
            request(site, False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--blackhole", action="store_true")
    parser.add_argument("--watch", action="store_true")
    args = parser.parse_args()
    main(args.blackhole, args.watch)
