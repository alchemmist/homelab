"""One native-to-Pod return per acknowledged activation, under the same node mutex."""

import json
import os
import subprocess
import time
from pathlib import Path

from writer_acceptance import confirm, native_identity
from writer_capacity import require_capacity
from writer_cluster import identity, query
from writer_first_grant import accept, native_fenced, waiter
from writer_once import LOCK_PIN, PERMIT_PIN
from writer_permit import OWNER, readmit, require_closed
from writer_prestart import KUBECONFIG, require_denial, verify
from writer_timer import receipt, sync

UNIT = "homelab-vpn-workload-primary.service"


def writer_visible(name, pinned):
    """A Ready projection may precede exec/flock/open; observe only the granted process."""
    uid, _, pid, start = pinned
    proc = Path("/proc", str(pid))
    if (proc / "stat").read_text().rsplit(")", 1)[1].split()[19] != start:
        raise RuntimeError("Granted process changed before return acceptance")
    try:
        current = identity(name, uid, LOCK_PIN)
    except (RuntimeError, FileNotFoundError):
        return False
    if current[:4] != pinned:
        raise RuntimeError("Different writer after return grant")
    return True


def resume(watchdog, journal, boot):
    if (
        not (journal / "coordinator-released").is_file()
        or (journal / "coordinator-released").read_text() != boot
        or os.path.lexists(journal / "return-intent")
    ):
        raise RuntimeError("Existing workload transition requires inspection")
    saved = json.loads((journal / "accepted-owner").read_bytes())
    owner = tuple(saved["owner"])
    old = saved["retired_uid"]
    accepted = json.loads((journal / "native-recovery-accepted").read_bytes())
    if (
        saved["boot"] != boot
        or accepted != {"phase": "native-recovery-accepted", "uid": old, "boot": boot}
        or native_identity(*LOCK_PIN) != owner
    ):
        raise RuntimeError("Native writer no longer matches accepted ownership")
    if time.monotonic() - saved["accepted"] < 1800:
        return {"mode": "native", "return_deferred": True}

    try:
        require_capacity()
    except (OSError, RuntimeError, ValueError):
        return {
            "mode": "native",
            "return_deferred": True,
            "reason": "capacity-unconfirmed",
        }

    def transfer(session):
        def preflight():
            require_capacity()
            native_fenced()
            require_denial()
            require_closed()
            if (
                session.poll() is not None
                or os.path.lexists(OWNER / "native-admission.sock")
                or native_identity(*LOCK_PIN) != owner
            ):
                raise RuntimeError("Cannot stop commissioned native owner")

        preflight()
        [pod] = query(
            "kubectl",
            "--kubeconfig=" + KUBECONFIG,
            "--request-timeout=4s",
            "-n",
            "x-ui",
            "get",
            "pods",
            "-l",
            "app.kubernetes.io/name=x-ui",
            "-o",
            "json",
        )["items"]
        meta = pod["metadata"]
        uid = meta["uid"]
        name = meta["name"]
        pinned = waiter(uid, native_return=True)
        if uid == old:
            raise RuntimeError("Retired Pod unexpectedly present")
        confirm(session, *LOCK_PIN, expected=owner)
        preflight()
        if waiter(uid, native_return=True) != pinned:
            raise RuntimeError("Waiter changed before native stop")
        receipt(journal, "return-intent", {"uid": uid, "owner": owner, "boot": boot})
        deadline = time.monotonic() + 52

        def bounded():
            if session.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError("Return requires inspection")

        preflight()
        bounded()
        subprocess.run(["/usr/bin/systemctl", "stop", UNIT], check=True, timeout=32)

        def retired():
            bounded()
            native_fenced()
            require_closed()
            verify(old, *LOCK_PIN)
            fields = dict(
                line.split("=", 1)
                for line in subprocess.check_output(
                    [
                        "/usr/bin/systemctl",
                        "show",
                        UNIT,
                        "-p",
                        "ActiveState",
                        "-p",
                        "MainPID",
                        "-p",
                        "Job",
                        "-p",
                        "Restart",
                    ],
                    text=True,
                    timeout=2,
                ).splitlines()
            )
            if (
                fields
                != {
                    "ActiveState": "inactive",
                    "MainPID": "0",
                    "Job": "",
                    "Restart": "no",
                }
                or Path("/proc", str(owner[0])).exists()
                or os.path.lexists(OWNER / "native-admission.sock")
                or waiter(uid, native_return=True) != pinned
            ):
                raise RuntimeError("Native retirement or waiter not confirmed")
            bounded()

        readmit(session, PERMIT_PIN, retired)
        while True:
            bounded()
            row = query(
                "kubectl",
                "--kubeconfig=" + KUBECONFIG,
                "--request-timeout=3s",
                "-n",
                "x-ui",
                "get",
                "pod",
                name,
                "-o",
                "json",
            )
            [c] = row["status"]["containerStatuses"]
            if (
                row["metadata"]["uid"] != uid
                or c["containerID"] != "containerd://" + pinned[1]
            ):
                raise RuntimeError("Granted waiter changed")
            if c["ready"] is True and writer_visible(name, pinned):
                break
            time.sleep(0.15)
        accept(session, name, pinned, LOCK_PIN, decision_deadline=deadline)
        receipt(journal, "return-accepted", {"uid": uid, "boot": boot})
        return {"mode": "kubernetes", "warm_return": True}

    result = watchdog.coordinated_return(workload_transfer=transfer)
    if result.get("return_deferred") is True:
        return {"mode": "native", "return_deferred": True}
    if result != {"mode": "kubernetes", "warm_return": True}:
        raise RuntimeError("Unconfirmed return release")
    receipt(journal, "return-released", {"boot": boot})
    dest = journal.with_name("completed-" + str(journal.stat().st_ino))
    if os.path.lexists(dest):
        raise RuntimeError("Previous journal archive exists")
    journal.rename(dest)
    sync(dest.parent)
    return result
