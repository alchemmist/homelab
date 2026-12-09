"""NL first writer commissioning only. Never dispatched by a periodic tick."""

import fcntl
import json
import os
import socket
import stat
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, cast

from writer_argo import patch
from writer_capacity import require_capacity
from writer_first_cycle import commissioned_source
from writer_first_grant import native_fenced
from writer_native_admission import commissioned
from writer_permit import HELD, OWNER, require_closed
from writer_prestart import KUBECONFIG, LOCK

if TYPE_CHECKING:
    from server import Watchdog

if TYPE_CHECKING:
    from server import Watchdog

BASE = Path("/var/lib/homelab-ha-staging/first-writer-receipts")
SOURCE = BASE / "1796571549198543553-old-writer.json"
JOURNAL = BASE / "first-writer-transaction"
LOCK_PIN = (2049, 140353)
PERMIT_PIN = (2049, 140386)


def ready() -> None:
    """Refuse to run unless the reviewed commissioning invariants all hold."""
    require_closed()
    for path, pin in [(LOCK, LOCK_PIN), (OWNER / HELD, PERMIT_PIN)]:
        st = path.lstat()
        if not (
            st.st_mode == stat.S_IFREG | 0o444
            and st.st_uid == 0
            and st.st_nlink == 1
            and (st.st_dev, st.st_ino) == pin
        ):
            refusal = "Commissioned inode changed"
            raise RuntimeError(refusal)
    if os.path.lexists(OWNER / "native-admission.sock"):
        refusal = "Prior native admission requires inspection"
        raise RuntimeError(refusal)
    commissioned(lambda: 3)
    if not os.access("/usr/local/sbin/homelab-vpn-fresh-tunnels", os.X_OK):
        refusal = "Missing tunnel witness"
        raise RuntimeError(refusal)


def execute(watchdog: "Watchdog") -> "dict[str, object]":
    """Run the one-shot first writer commissioning under the node mutex."""
    from server import STATE_DIR

    if socket.gethostname() != "socrat-2" or watchdog.state != Path(STATE_DIR) or os.geteuid() != 0:
        refusal = "Not the commissioned NL host"
        raise RuntimeError(refusal)
    if (
        watchdog.config.get("timer_policy") != "workload-only-v1"
        or watchdog.config.get("persistent_witness") is not True
    ):
        refusal = "Workload coordinator policy not selected"
        raise RuntimeError(refusal)
    k = [
        "/usr/local/bin/k3s",
        "kubectl",
        "--kubeconfig=" + KUBECONFIG,
        "--request-timeout=4s",
    ]
    mutex_path = watchdog.state / "lock"
    fd = os.open(mutex_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as mutex:
        try:
            fcntl.flock(mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            refusal = "Another NL ownership transaction holds the node mutex"
            raise RuntimeError(refusal) from exc
        info = os.fstat(fd)
        if not (
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 0
            and info.st_nlink == 1
            and not info.st_mode & 0o022
            and os.path.samestat(info, mutex_path.lstat())
        ):
            refusal = "Unexpected NL node mutex identity"
            raise RuntimeError(refusal)
        for path in [SOURCE, BASE]:
            st = path.lstat()
            if (
                st.st_uid != 0
                or st.st_mode & 0o022
                or not (stat.S_ISDIR(st.st_mode) if path == BASE else stat.S_ISREG(st.st_mode))
            ):
                refusal = "Unsafe source receipt"
                raise RuntimeError(refusal)
        old = cast("dict[str, object]", json.loads(SOURCE.read_bytes()))

        def gate() -> None:
            require_capacity()
            if any(os.path.lexists(watchdog.state / name) for name in ("active", "inhibit")):
                refusal = "Legacy failover state not clear"
                raise RuntimeError(refusal)
            for unit in ("homelab-vpn-watchdog.timer", "homelab-vpn-watchdog.service"):
                if subprocess.check_output(
                    ["systemctl", "show", unit, "-p", "ActiveState", "-p", "Job"],
                    text=True,
                    timeout=3,
                ).splitlines() not in (
                    ["ActiveState=inactive", "Job="],
                    ["Job=", "ActiveState=inactive"],
                ):
                    refusal = "Legacy timer or job not inhibited"
                    raise RuntimeError(refusal)
            native_fenced()
            ready()

        if os.path.lexists(JOURNAL):
            refusal = "Prior commissioning transaction requires inspection"
            raise RuntimeError(refusal)
        gate()
        commissioned_source(old)
        patch(
            cast(
                "dict[str, object]",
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
            ),
            "fence",
        )
        result = watchdog.coordinated_first_cycle(k, old, LOCK_PIN, PERMIT_PIN, JOURNAL, gate)
        if result == {"commissioning_deferred": True}:
            return result
        record_release(result, old, JOURNAL)
        return result


def record_release(result: "dict[str, object]", old: "dict[str, object]", journal: Path) -> None:
    """Publish eligibility only after the SSH coordinator confirmed RELEASED."""
    if result == {"mode": "kubernetes", "warm_return": True}:
        phase = "workload-accepted"
    elif result == {"mode": "native", "first_migration_recovered": True}:
        phase = "native-recovery-accepted"
    else:
        refusal = "Not an accepted first writer outcome"
        raise RuntimeError(refusal)
    accepted = cast("dict[str, object]", json.loads((journal / phase).read_bytes()))
    if not (
        accepted["phase"] == phase
        and accepted["uid"] == old["uid"]
        and accepted["boot"] == old["boot"]
    ):
        refusal = "First writer acceptance does not match the transaction"
        raise RuntimeError(refusal)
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
