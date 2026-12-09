"""One-shot exec admission on an already exclusively bound transaction socket."""

import os
import socket
import stat
import struct
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

from direct_sockets import parent_owns_barrier, verify_nl_writer_exit
from writer_acceptance import native_identity
from writer_first_grant import native_fenced
from writer_prestart import verify

if TYPE_CHECKING:
    from collections.abc import Callable

SO_PEERCRED = cast("int", getattr(socket, "SO_PEERCRED", 17))


def admit(
    listener: "socket.socket",
    coordinator: "subprocess.Popen[bytes]",
    old: "dict[str, object]",
    lock_pin: "tuple[int, int]",
    executable: Path,
    deadline: float,
) -> "tuple[int, str]":
    """Require exact unit MainPID holding the lifetime flock through the last veto."""

    def remaining() -> float:
        left = deadline - time.monotonic()
        if left <= 0 or coordinator.poll() is not None:
            refusal = "No valid writer transaction"
            raise RuntimeError(refusal)
        return left

    listener.settimeout(min(remaining(), 4))
    with listener.accept()[0] as peer:
        peer.settimeout(min(remaining(), 2))
        pid, uid, _ = struct.unpack(
            "3i",
            peer.getsockopt(socket.SOL_SOCKET, SO_PEERCRED, struct.calcsize("3i")),
        )
        if uid != 0 or pid <= 1 or peer.recv(32) != b"LOCKED\n":
            refusal = "Unexpected native admission request"
            raise RuntimeError(refusal)
        proc = Path("/proc", str(pid))

        def identity() -> str:
            value = subprocess.check_output(
                [
                    "/usr/bin/systemctl",
                    "show",
                    "homelab-vpn-workload-primary.service",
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
                refusal = "Native launcher identity or lock mismatch"
                raise RuntimeError(refusal)
            return st

        first = identity()
        native_fenced()
        verify_nl_writer_exit(old)
        verify(cast("str", old["uid"]), *lock_pin)
        native_fenced()
        if first != identity():
            refusal = "Native launcher changed during retirement checks"
            raise RuntimeError(refusal)
        remaining()
        peer.sendall(b"EXEC\n")
        return pid, first


def commissioned(remaining: "Callable[[], float]") -> None:
    """Reject any legacy ExecStart, stale unit state, or non-pinned read-only mounts."""
    executable = Path("/usr/local/libexec/vpn-writer-native-gate")
    address = Path("/var/lib/homelab-vpn-owner/native-admission.sock")
    unit = "homelab-vpn-workload-primary.service"
    remaining()
    data = subprocess.check_output(
        [
            "/usr/bin/systemctl",
            "show",
            unit,
            "-p",
            "ExecStart",
            "-p",
            "ActiveState",
            "-p",
            "Job",
            "-p",
            "Restart",
            "-p",
            "MainPID",
            "-p",
            "BindReadOnlyPaths",
        ],
        text=True,
        timeout=min(3, remaining()),
    )
    fields = dict(line.split("=", 1) for line in data.splitlines())
    cmd = fields["ExecStart"]
    mounts = {entry.removesuffix(":rbind") for entry in fields["BindReadOnlyPaths"].split()}
    if (
        fields["ActiveState"] != "inactive"
        or fields["MainPID"] != "0"
        or fields["Job"]
        or fields["Restart"] != "no"
        or not cmd.startswith("{ path=/writer-native-gate ; argv[]=/writer-native-gate ;")
        or cmd.count("path=") != 1
        or not {
            str(executable) + ":/writer-native-gate",
            str(address) + ":/run/vpn-owner/native-admission.sock",
            "/var/lib/homelab-vpn-owner/writer.lock:/run/vpn-owner/writer.lock",
        }
        <= mounts
    ):
        refusal = "Exec-time native admission not commissioned"
        raise RuntimeError(refusal)


def start_retired(
    coordinator: "subprocess.Popen[bytes]",
    old: "dict[str, object]",
    lock_pin: "tuple[int, int]",
    deadline: float,
) -> "tuple[object, ...]":
    """Start the commissioned native unit once, under the enclosing durable transaction."""
    executable = Path("/usr/local/libexec/vpn-writer-native-gate")
    address = Path("/var/lib/homelab-vpn-owner/native-admission.sock")
    unit = "homelab-vpn-workload-primary.service"

    def remaining() -> float:
        left = deadline - time.monotonic()
        if left <= 0 or coordinator.poll() is not None:
            refusal = "No valid writer transaction"
            raise RuntimeError(refusal)
        return left

    commissioned(remaining)
    native_fenced()
    verify_nl_writer_exit(old)
    verify(cast("str", old["uid"]), *lock_pin)
    commissioned(remaining)
    parent = address.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0 or parent.st_mode & 0o022:
        refusal = "Unsafe admission directory"
        raise RuntimeError(refusal)
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
        listener.bind(str(address))
        bound = address.lstat()
        address.chmod(0o600)
        listener.listen(1)
        try:
            subprocess.run(
                ["/usr/bin/systemctl", "start", "--no-block", unit],
                check=True,
                timeout=min(3, remaining()),
            )
            pid, start = admit(listener, coordinator, old, lock_pin, executable, deadline)
            while True:
                proc = Path("/proc", str(pid))
                if (proc / "stat").read_text().rsplit(")", 1)[1].split()[19] != start:
                    refusal = "Granted process changed"
                    raise RuntimeError(refusal)
                try:
                    owner: tuple[object, ...] = native_identity(*lock_pin)
                except (RuntimeError, FileNotFoundError):
                    time.sleep(min(0.1, remaining()))
                    continue
                if owner[:2] != (pid, start):
                    refusal = "Different native owner after grant"
                    raise RuntimeError(refusal)
                remaining()
                return owner
        finally:
            if not os.path.samestat(bound, address.lstat()):
                refusal = "Admission socket identity changed"
                raise RuntimeError(refusal)
            address.unlink()
