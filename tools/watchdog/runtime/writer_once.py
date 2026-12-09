"""NL first writer commissioning only. Never dispatched by a periodic tick."""

import fcntl
import json
import os
import socket
import stat
import subprocess
from pathlib import Path

from writer_argo import patch
from writer_capacity import require_capacity
from writer_first_cycle import commissioned_source
from writer_first_grant import native_fenced
from writer_native_admission import commissioned
from writer_permit import OWNER, HELD, require_closed
from writer_prestart import LOCK, KUBECONFIG

BASE = Path("/var/lib/homelab-ha-staging/first-writer-receipts")
SOURCE = BASE / "1796571549198543553-old-writer.json"
JOURNAL = BASE / "first-writer-transaction"
LOCK_PIN = (2049, 140353)
PERMIT_PIN = (2049, 140386)


def ready():
    require_closed()
    for path, pin in [(LOCK, LOCK_PIN), (OWNER / HELD, PERMIT_PIN)]:
        st = path.lstat()
        if not (
            st.st_mode == stat.S_IFREG | 0o444
            and st.st_uid == 0
            and st.st_nlink == 1
            and (st.st_dev, st.st_ino) == pin
        ):
            raise RuntimeError("Commissioned inode changed")
    if os.path.lexists(OWNER / "native-admission.sock"):
        raise RuntimeError("Prior native admission requires inspection")
    commissioned(lambda: 3)
    if not os.access("/usr/local/sbin/homelab-vpn-fresh-tunnels", os.X_OK):
        raise RuntimeError("Missing tunnel witness")


def execute(watchdog):
    from server import STATE_DIR

    if (
        socket.gethostname() != "socrat-2"
        or watchdog.state != Path(STATE_DIR)
        or os.geteuid() != 0
    ):
        raise RuntimeError("Not the commissioned NL host")
    if (
        watchdog.config.get("timer_policy") != "workload-only-v1"
        or watchdog.config.get("persistent_witness") is not True
    ):
        raise RuntimeError("Workload coordinator policy not selected")
    k = ["/usr/local/bin/k3s", "kubectl", "--kubeconfig=" + KUBECONFIG, "--request-timeout=4s"]
    mutex_path = watchdog.state / "lock"
    fd = os.open(mutex_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as mutex:
        try:
            fcntl.flock(mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(
                "Another NL ownership transaction holds the node mutex"
            ) from exc
        info = os.fstat(fd)
        if not (
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 0
            and info.st_nlink == 1
            and not info.st_mode & 0o022
            and os.path.samestat(info, mutex_path.lstat())
        ):
            raise RuntimeError("Unexpected NL node mutex identity")
        for path in [SOURCE, BASE]:
            st = path.lstat()
            if (
                st.st_uid != 0
                or st.st_mode & 0o022
                or not (
                    stat.S_ISDIR(st.st_mode)
                    if path == BASE
                    else stat.S_ISREG(st.st_mode)
                )
            ):
                raise RuntimeError("Unsafe source receipt")
        old = json.loads(SOURCE.read_bytes())

        def gate():
            require_capacity()
            if any(
                os.path.lexists(watchdog.state / name) for name in ("active", "inhibit")
            ):
                raise RuntimeError("Legacy failover state not clear")
            for unit in ("homelab-vpn-watchdog.timer", "homelab-vpn-watchdog.service"):
                if subprocess.check_output(
                    ["systemctl", "show", unit, "-p", "ActiveState", "-p", "Job"],
                    text=True,
                    timeout=3,
                ).splitlines() not in (
                    ["ActiveState=inactive", "Job="],
                    ["Job=", "ActiveState=inactive"],
                ):
                    raise RuntimeError("Legacy timer or job not inhibited")
            native_fenced()
            ready()

        if os.path.lexists(JOURNAL):
            raise RuntimeError("Prior commissioning transaction requires inspection")
        gate()
        commissioned_source(old)
        patch(
            json.loads(
                subprocess.check_output(
                    [
                        *k,
                        "-n",
                        "argocd",
                        "get",
                        "application.argoproj.io",
                        "x-ui",
                        "-o",
                        "json",
                    ],
                    timeout=5,
                )
            ),
            "fence",
        )
        result = watchdog.coordinated_first_cycle(
            k, old, LOCK_PIN, PERMIT_PIN, JOURNAL, gate
        )
        if result == {"commissioning_deferred": True}:
            return result
        record_release(result, old, JOURNAL)
        return result


def record_release(result, old, journal):
    """Publish eligibility only after the SSH coordinator confirmed RELEASED."""
    if result == {"mode": "kubernetes", "warm_return": True}:
        phase = "workload-accepted"
    elif result == {"mode": "native", "first_migration_recovered": True}:
        phase = "native-recovery-accepted"
    else:
        raise RuntimeError("Not an accepted first writer outcome")
    accepted = json.loads((journal / phase).read_bytes())
    if not (
        accepted["phase"] == phase
        and accepted["uid"] == old["uid"]
        and accepted["boot"] == old["boot"]
    ):
        raise RuntimeError("First writer acceptance does not match the transaction")
    with (journal / "coordinator-released").open("x") as out:
        json.dump(
            {
                "mode": result["mode"],
                "source_uid": old["uid"],
                "boot": old["boot"],
                "phase": phase,
            },
            out,
        )
        out.flush()
        os.fsync(out.fileno())
    fd = os.open(journal, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
