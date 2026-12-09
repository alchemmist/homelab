"""One native-to-Pod return per acknowledged activation, under the same node mutex."""

import json
import os
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

from writer_acceptance import confirm, native_identity
from writer_capacity import require_capacity
from writer_cluster import identity, query
from writer_first_grant import accept, native_fenced, waiter
from writer_once import LOCK_PIN, PERMIT_PIN
from writer_permit import OWNER, readmit, require_closed
from writer_prestart import KUBECONFIG, require_denial, verify
from writer_timer import receipt, sync

if TYPE_CHECKING:
    from server import Watchdog

UNIT = "homelab-vpn-workload-primary.service"
RETURN_DEFER_SECONDS = 1800


def writer_visible(name: str, pinned: "tuple[str, str, int, str]") -> bool:
    """Observe only the granted process: a Ready projection may precede its flock."""
    uid, _, pid, start = pinned
    proc = Path("/proc", str(pid))
    if (proc / "stat").read_text().rsplit(")", 1)[1].split()[19] != start:
        refusal = "Granted process changed before return acceptance"
        raise RuntimeError(refusal)
    try:
        current = identity(name, uid, LOCK_PIN)
    except (RuntimeError, FileNotFoundError):
        return False
    if current[:4] != pinned:
        refusal = "Different writer after return grant"
        raise RuntimeError(refusal)
    return True


def resume(watchdog: "Watchdog", journal: Path, boot: str) -> "dict[str, object]":
    """Resume one acknowledged return-only transition from its durable journal."""
    if (
        not (journal / "coordinator-released").is_file()
        or (journal / "coordinator-released").read_text() != boot
        or os.path.lexists(journal / "return-intent")
    ):
        refusal = "Existing workload transition requires inspection"
        raise RuntimeError(refusal)
    saved = cast("dict[str, object]", json.loads((journal / "accepted-owner").read_bytes()))
    owner: tuple[object, ...] = tuple(cast("list[object]", saved["owner"]))
    old = cast("str", saved["retired_uid"])
    accepted = cast(
        "dict[str, object]", json.loads((journal / "native-recovery-accepted").read_bytes())
    )
    if (
        saved["boot"] != boot
        or accepted != {"phase": "native-recovery-accepted", "uid": old, "boot": boot}
        or native_identity(*LOCK_PIN) != owner
    ):
        refusal = "Native writer no longer matches accepted ownership"
        raise RuntimeError(refusal)
    if time.monotonic() - cast("float", saved["accepted"]) < RETURN_DEFER_SECONDS:
        return {"mode": "native", "return_deferred": True}

    try:
        require_capacity()
    except (OSError, RuntimeError, ValueError):
        return {
            "mode": "native",
            "return_deferred": True,
            "reason": "capacity-unconfirmed",
        }

    def transfer(session: "subprocess.Popen[bytes]") -> "dict[str, object]":
        def preflight() -> None:
            require_capacity()
            native_fenced()
            require_denial()
            require_closed()
            if (
                session.poll() is not None
                or os.path.lexists(OWNER / "native-admission.sock")
                or native_identity(*LOCK_PIN) != owner
            ):
                refusal = "Cannot stop commissioned native owner"
                raise RuntimeError(refusal)

        preflight()
        [pod] = cast(
            "list[dict[str, object]]",
            query(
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
            )["items"],
        )
        meta = cast("dict[str, object]", pod["metadata"])
        uid = cast("str", meta["uid"])
        name = cast("str", meta["name"])
        pinned = waiter(uid, native_return=True)
        if uid == old:
            refusal = "Retired Pod unexpectedly present"
            raise RuntimeError(refusal)
        confirm(session, *LOCK_PIN, expected=owner)
        preflight()
        if waiter(uid, native_return=True) != pinned:
            refusal = "Waiter changed before native stop"
            raise RuntimeError(refusal)
        receipt(journal, "return-intent", {"uid": uid, "owner": owner, "boot": boot})
        deadline = time.monotonic() + 52

        def bounded() -> None:
            if session.poll() is not None or time.monotonic() >= deadline:
                refusal = "Return requires inspection"
                raise RuntimeError(refusal)

        preflight()
        bounded()
        subprocess.run(["/usr/bin/systemctl", "stop", UNIT], check=True, timeout=32)

        def retired() -> None:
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
                refusal = "Native retirement or waiter not confirmed"
                raise RuntimeError(refusal)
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
            [c] = cast(
                "list[dict[str, object]]",
                cast("dict[str, object]", row["status"])["containerStatuses"],
            )
            if (
                cast("dict[str, object]", row["metadata"])["uid"] != uid
                or c["containerID"] != "containerd://" + pinned[1]
            ):
                refusal = "Granted waiter changed"
                raise RuntimeError(refusal)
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
        refusal = "Unconfirmed return release"
        raise RuntimeError(refusal)
    receipt(journal, "return-released", {"boot": boot})
    dest = journal.with_name("completed-" + str(journal.stat().st_ino))
    if os.path.lexists(dest):
        refusal = "Previous journal archive exists"
        raise RuntimeError(refusal)
    journal.rename(dest)
    sync(dest.parent)
    return result
