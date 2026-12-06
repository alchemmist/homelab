"""Fixture-only socket evidence, run in a private loopback-only netns."""

import runpy
import socket
import sys
from contextlib import ExitStack
from pathlib import Path

v = runpy.run_path("tools/watchdog/runtime/direct_sockets.py")
want = v["expected"]("public")
if sys.argv[1] == "owned":
    p = Path("/proc") / str(int(sys.argv[2]))
    if p.joinpath("ns/net").stat().st_ino != Path("/proc/self/ns/net").stat().st_ino:
        failure = "fixture process is not in the target netns"
        raise SystemExit(failure)
    status = dict(
        line.split(":", 1) for line in p.joinpath("status").read_text().splitlines() if ":" in line
    )
    if set(status["Uid"].split()) != {"65532"} or int(status["CapEff"], 16) != 0:
        failure = "fixture process must be non-root without effective caps"
        raise SystemExit(failure)
    owned = {
        int(link[8:-1])
        for entry in p.joinpath("fd").iterdir()
        if (link := str(entry.readlink())).startswith("socket:[")
    }
    tables = {n: Path("/proc/net", n).read_text() for n in ("tcp", "udp", "tcp6", "udp6")}
    v["verify"]("public", v["listeners"](tables), owned)
    print("verified nine listener inodes; non-root; no effective caps")
else:
    with ExitStack() as stack:
        for proto, ip, port in want:
            kind = socket.SOCK_STREAM if proto == "tcp" else socket.SOCK_DGRAM
            sock = stack.enter_context(socket.socket(type=kind))
            if proto == "tcp":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((ip, port))
            if proto == "tcp":
                sock.listen(1)
        print("nine simultaneous fresh binds; TCP listen verified")
