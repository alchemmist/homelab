"""Disposable Linux network namespace only: packet fence with both userspace guards paused."""

import os
from pathlib import Path
import signal
import socket
import subprocess as sp
import time

import struct
from renewal_wire import QUESTION
from tools.private_api_dns.lease_clock import boot_elapsed
from tools.private_api_dns.source_guard import start_guard

PORT = 25457


def dig(port, tcp=False):
    ident = int.from_bytes(os.urandom(2), "big")
    q = struct.pack("!6H", ident, 256, 1, 0, 0, 0) + QUESTION
    try:
        with socket.socket(
            type=socket.SOCK_STREAM if tcp else socket.SOCK_DGRAM
        ) as sock:
            sock.settimeout(0.45)
            sock.connect(("127.0.0.1", port))
            sock.sendall((struct.pack("!H", len(q)) if tcp else b"") + q)
            if tcp:
                with sock.makefile("rb") as f:
                    prefix = f.read(2)
                    if len(prefix) != 2:
                        return False
                    data = f.read(struct.unpack("!H", prefix)[0])
            else:
                data = sock.recv(512)
    except (TimeoutError, ConnectionError):
        return False
    return (
        len(data) > 12
        and struct.unpack("!H", data[:2])[0] == ident
        and data.endswith(
            struct.pack("!HHIH", 1, 1, 0, 4) + socket.inet_aton("10.250.0.1")
        )
    )


def nft(script):
    sp.run(["nft", "-f", "-"], input=script, text=True, check=True, timeout=2)


def child(pid):
    pids = Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
    assert len(pids) == 1
    return int(pids[0])


def require_private_netns():
    if (
        os.readlink("/proc/self/ns/net") == os.environ["TRIAL_PARENT_NETNS"]
        or Path("/proc/self/uid_map").read_text().split()[-1] != "1"
        or {name for _, name in socket.if_nameindex()} != {"lo"}
    ):
        raise ValueError("ISOLATED_NETNS_REQUIRED")


def main():
    require_private_netns()
    sp.run(["ip", "link", "set", "lo", "up"], check=True)
    nft(f"""add table inet private_api_trial
add set inet private_api_trial allowed {{ type inet_service; flags timeout; }}
add chain inet private_api_trial out {{ type filter hook output priority filter; policy accept; }}
add rule inet private_api_trial out udp sport {PORT} udp sport @allowed accept
add rule inet private_api_trial out udp sport {PORT} counter drop
add rule inet private_api_trial out tcp sport {PORT} tcp sport @allowed accept
add rule inet private_api_trial out tcp sport {PORT} counter drop
""")
    deadline = boot_elapsed() + 15
    outer = start_guard("home", PORT, deadline)
    fds = []
    try:
        time.sleep(0.8)
        assert not dig(PORT) and not dig(PORT, True)
        remaining = int(deadline - boot_elapsed()) - 2
        assert remaining > 4
        nft(
            f"add element inet private_api_trial allowed {{ {PORT} timeout {remaining}s }}"
        )
        assert dig(PORT) and dig(PORT, True)
        inner = child(outer.pid)
        core = child(inner)
        for pid in (outer.pid, inner):
            fd = os.pidfd_open(pid)
            fds.append(fd)
            signal.pidfd_send_signal(fd, signal.SIGSTOP)
            end = boot_elapsed() + 1
            while (
                Path(f"/proc/{pid}/status").read_text().split("State:", 1)[1].strip()[0]
                != "T"
            ):
                assert boot_elapsed() < end
                time.sleep(0.01)
        assert dig(PORT) and dig(PORT, True)
        time.sleep(max(0, deadline - boot_elapsed()))
        assert not dig(PORT) and not dig(PORT, True)
        assert Path(f"/proc/{core}/comm").read_text().strip() == "coredns"
        # Positive control only in this isolated namespace: the unexpired process
        # answers again when the *kernel* gate briefly reopens, without any SIGCONT.
        nft(f"add element inet private_api_trial allowed {{ {PORT} timeout 3s }}")
        assert dig(PORT) and dig(PORT, True)
        print(
            "Both guards still stopped: kernel timeout withdrew UDP/TCP; isolated re-open proved CoreDNS was still serving.",
            flush=True,
        )
    finally:
        outer.kill()
        outer.wait(timeout=4)
        for fd in fds:
            os.close(fd)


if __name__ == "__main__":
    main()
