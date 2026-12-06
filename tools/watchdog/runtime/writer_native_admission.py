"""One-shot exec admission on an already exclusively bound transaction socket."""

import socket
import struct
import subprocess
import time
from pathlib import Path

from direct_sockets import parent_owns_barrier, verify_nl_writer_exit
from writer_prestart import verify


def admit(listener, coordinator, old, lock_pin, executable, deadline):
    """Require exact unit MainPID holding the lifetime flock through the last veto."""

    def remaining():
        left = deadline - time.monotonic()
        if left <= 0 or coordinator.poll() is not None:
            raise RuntimeError("No valid writer transaction")
        return left

    listener.settimeout(min(remaining(), 4))
    with listener.accept()[0] as peer:
        peer.settimeout(min(remaining(), 2))
        pid, uid, _ = struct.unpack(
            "3i",
            peer.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
            ),
        )
        if uid != 0 or pid <= 1 or peer.recv(32) != b"LOCKED\n":
            raise RuntimeError("Unexpected native admission request")
        proc = Path("/proc", str(pid))

        def identity():
            value = subprocess.check_output(
                [
                    "systemctl",
                    "show",
                    "homelab-vpn-primary.service",
                    "--value",
                    "-p",
                    "MainPID",
                ],
                text=True,
                timeout=min(remaining(), 2),
            )
            st = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
            if (
                int(value) != pid
                or not (proc / "exe").samefile(executable)
                or not parent_owns_barrier(
                    Path("/proc/locks").read_text().splitlines(), pid, *lock_pin
                )
            ):
                raise RuntimeError("Native launcher identity or lock mismatch")
            return st

        first = identity()
        verify_nl_writer_exit(old)
        verify(old["uid"], *lock_pin)
        if first != identity():
            raise RuntimeError("Native launcher changed during retirement checks")
        remaining()
        peer.sendall(b"EXEC\n")
        return pid, first
