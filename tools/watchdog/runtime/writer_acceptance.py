"""Verify native NL ownership around an independent fresh two-tunnel witness."""

import os
import stat
import subprocess
import time
from pathlib import Path

from direct_sockets import parent_owns_barrier

DB = Path("/srv/x-ui-lab/db/x-ui.db")
LOCK = Path("/var/lib/homelab-vpn-owner/writer.lock")
EXE = Path("/opt/homelab-vpn-failover/primary/app/x-ui")


def native_identity(device: int, inode: int) -> "tuple[object, ...]":
    """Require systemd's current exact process, executable, DB fd and lifetime flock."""
    pid = int(
        subprocess.check_output(
            [
                "/usr/bin/systemctl",
                "show",
                "homelab-vpn-workload-primary.service",
                "--value",
                "-p",
                "MainPID",
            ],
            text=True,
            timeout=3,
        )
    )
    if pid <= 1:
        failure = "No native NL writer"
        raise RuntimeError(failure)
    proc = Path("/proc", str(pid))
    start = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
    lk = LOCK.lstat()
    db = DB.lstat()
    exe = EXE.stat()
    if not (
        lk.st_mode == stat.S_IFREG | 0o444
        and lk.st_uid == 0
        and lk.st_nlink == 1
        and (lk.st_dev, lk.st_ino) == (device, inode)
        and stat.S_ISREG(db.st_mode)
        and os.path.samestat((proc / "exe").stat(), exe)
        and any(os.path.samestat(fd.stat(), db) for fd in (proc / "fd").iterdir())
        and parent_owns_barrier(Path("/proc/locks").read_text().splitlines(), pid, device, inode)
    ):
        refused = "Native writer ownership not confirmed"
        raise RuntimeError(refused)
    return pid, start, exe.st_dev, exe.st_ino, db.st_dev, db.st_ino, device, inode


def confirm(
    lock: "subprocess.Popen[bytes]",
    device: int,
    inode: int,
    *,
    expected: "tuple[object, ...] | None" = None,
    deadline: "float | None" = None,
) -> None:
    """Do not release the claim on witness loss, ownership churn or coordinator loss."""
    if lock.poll() is not None:
        failure = "Coordinator disconnected"
        raise RuntimeError(failure)
    before = native_identity(device, inode)
    if expected is not None and before != expected:
        failure = "Not the granted native writer"
        raise RuntimeError(failure)
    budget = 15 if deadline is None else min(15, deadline - time.monotonic())
    if budget <= 0:
        failure = "No recovery witness budget"
        raise RuntimeError(failure)
    subprocess.run(
        ["/usr/local/sbin/homelab-vpn-fresh-tunnels"],
        check=True,
        timeout=budget,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if (
        native_identity(device, inode) != before
        or lock.poll() is not None
        or (deadline is not None and time.monotonic() >= deadline)
    ):
        failure = "Native writer or coordinator changed during acceptance"
        raise RuntimeError(failure)
