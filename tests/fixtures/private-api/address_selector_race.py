"""One loopback destination, distinct immutable CoreDNS responders; namespace rehearsal only."""

import secrets
import socket
import struct
import subprocess as sp
import tempfile
import time
from pathlib import Path

from kernel_expiry import PORT, dig, nft, require_private_netns
from late_kernel_vote import TABLE, admission, window
from renewal_wire import QUESTION
from selector_cas import marker, create_marker
from selector_race import race_batches
from tools.private_api_dns.leased_source import corefile
from tools.private_api_dns.shadow import SITES

ENDS = {"home": "127.0.0.2", "moscow": "127.0.0.3"}


def select(old, tag, site):
    lines = [
        f"delete set {TABLE} {marker(old)}",
        create_marker(tag),
        admission(tag),
        f"flush chain {TABLE} route",
        f"flush chain {TABLE} out",
    ]
    for proto in ("udp", "tcp"):
        lines.extend(
            [
                f"add rule {TABLE} route ip daddr 127.0.0.1 {proto} dport {PORT} dnat ip to {ENDS[site]}",
                f"add rule {TABLE} out ct direction reply ct reply ip saddr {ENDS[site]} {proto} sport @w_{tag} {proto} sport @a_{tag} accept",
                f"add rule {TABLE} out {proto} sport {PORT} drop",
            ]
        )
    return "\n".join(lines)


def held_query(s):
    q = struct.pack("!6H", 171, 256, 1, 0, 0, 0) + QUESTION
    s.sendall(struct.pack("!H", len(q)) + q)

    def read(n):
        data = b""
        while len(data) < n:
            part = s.recv(n - len(data))
            if not part:
                raise EOFError
            data += part
        return data

    return read(struct.unpack("!H", read(2))[0])


def main():
    require_private_netns()
    sp.run(["ip", "link", "set", "lo", "up"], check=True)
    prev = secrets.token_hex(8)
    nft(
        f"add table {TABLE}\nadd chain {TABLE} route {{ type nat hook output priority dstnat; policy accept; }}\nadd chain {TABLE} out {{ type filter hook output priority filter; policy accept; }}\n"
        + create_marker(prev)
        + f"\nadd rule {TABLE} out udp sport {PORT} drop\nadd rule {TABLE} out tcp sport {PORT} drop"
    )
    with tempfile.TemporaryDirectory() as work:
        procs = []
        counts = dict.fromkeys(ENDS, 0)
        try:
            for site, ip in ENDS.items():
                cfg = Path(work) / site
                cfg.write_text(
                    corefile(site, PORT).replace("bind 127.0.0.1", f"bind {ip}")
                )
                procs.append(sp.Popen(["coredns", "-conf", cfg]))
            time.sleep(0.5)
            assert all(p.poll() is None for p in procs)
            for site in ENDS:
                tag = secrets.token_hex(8)
                nft(window(tag, 30) + "\n" + select(prev, tag, site))
                prev = tag
                assert dig(PORT, expected=SITES[site]) and dig(
                    PORT, True, expected=SITES[site]
                )
                if site == "home":
                    held = socket.create_connection(("127.0.0.1", PORT), timeout=0.7)
                    assert held_query(held).endswith(socket.inet_aton(SITES["home"]))
                else:
                    try:
                        held_query(held)
                    except (TimeoutError, EOFError, ConnectionError):
                        pass
                    else:
                        raise RuntimeError("OLD_TCP_PATH_ANSWERED")
                    finally:
                        held.close()
            for _ in range(12):
                tags = [secrets.token_hex(8) for _ in ENDS]
                nft("\n".join(window(t, 30) for t in tags))
                i = race_batches(
                    prev, [select(prev, t, s) for t, s in zip(tags, ENDS, strict=True)]
                )
                win = list(ENDS)[i]
                counts[win] += 1
                prev = tags[i]
                assert dig(PORT, expected=SITES[win]) and dig(
                    PORT, True, expected=SITES[win]
                )
                assert marker(tags[1 - i]) not in sp.check_output(
                    ["nft", "list", "sets", *TABLE.split()], text=True
                )
            print(
                "forced Home to Moscow, old TCP reply fenced; winning addresses on fresh UDP/TCP:",
                counts,
                flush=True,
            )
        finally:
            for p in procs:
                p.terminate()
                p.wait(timeout=4)


if __name__ == "__main__":
    main()
