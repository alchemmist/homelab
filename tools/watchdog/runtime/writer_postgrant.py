"""Bounded recovery only for a proven local tunnel listener loss on the granted Pod."""

import json
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

from writer_acceptance import confirm
from writer_cluster import identity, query
from writer_first_grant import native_fenced
from writer_native_admission import start_retired
from writer_permit import withdraw
from writer_prestart import CRI, require_denial

if TYPE_CHECKING:
    from collections.abc import Callable


def require_absent_udp() -> None:
    """Treat an external error, a failed census or one responding port as insufficient."""
    for port in (32085, 32086):
        rows = subprocess.check_output(
            ["/usr/bin/ss", "-Hlnu", "sport", "=", ":" + str(port)],
            text=True,
            timeout=2,
        )
        if rows.strip():
            refusal = "Cannot attribute dual-tunnel failure to absent NL listeners"
            raise RuntimeError(refusal)


def recover(
    session: "subprocess.Popen[bytes]",
    k: "list[str]",
    name: str,
    pinned: "tuple[str, str, int, str]",
    lock_pin: "tuple[int, int]",
    permit_pin: "tuple[int, int]",
    log: "Callable[[str], object]",
    deadline: float,
    *,
    accepted_owner: "Callable[[tuple[object, ...]], object] | None" = None,
) -> "dict[str, object]":
    """Hold future starts closed, delete exactly once and only start native after exit."""
    uid, cid, pid, start = pinned

    def bounded() -> None:
        if session.poll() is not None or time.monotonic() >= deadline:
            refusal = "No post-grant recovery budget or coordinator"
            raise RuntimeError(refusal)

    def evidence() -> None:
        bounded()
        native_fenced()
        require_denial()
        require_absent_udp()
        if identity(name, uid, lock_pin)[:4] != pinned:
            refusal = "Granted writer no longer identified"
            raise RuntimeError(refusal)
        bounded()

    evidence()
    rows = cast(
        "list[dict[str, object]]",
        query("crictl", "--config=" + CRI, "ps", "-o", "json")["containers"],
    )
    [row] = [
        c
        for c in rows
        if c["id"] == cid and cast("dict[str, object]", c["labels"])["io.kubernetes.pod.uid"] == uid
    ]
    old = {
        "uid": uid,
        "cid": cid,
        "pid": pid,
        "start": start,
        "sid": row["podSandboxId"],
        "boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
    }

    def get() -> "list[dict[str, object]]":
        return cast(
            "list[dict[str, object]]",
            json.loads(
                subprocess.check_output(
                    [
                        *k,
                        "-n",
                        "x-ui",
                        "get",
                        "pods",
                        "-l",
                        "app.kubernetes.io/name=x-ui",
                        "-o",
                        "json",
                    ],
                    timeout=4,
                )
            )["items"],
        )

    [pod] = get()
    meta = cast("dict[str, object]", pod["metadata"])
    if meta["uid"] != uid or meta["name"] != name or meta.get("deletionTimestamp"):
        refusal = "Pod changed before recovery"
        raise RuntimeError(refusal)
    log("closing-failed-grant")
    withdraw(session, permit_pin, evidence)
    bounded()
    require_absent_udp()
    native_fenced()
    bounded()
    log("deleting-failed-writer-once")
    options = {
        "apiVersion": "v1",
        "kind": "DeleteOptions",
        "preconditions": {"uid": uid, "resourceVersion": meta["resourceVersion"]},
    }
    subprocess.run(
        [*k, "delete", "--raw", "/api/v1/namespaces/x-ui/pods/" + name, "-f", "-"],
        input=json.dumps(options),
        text=True,
        stdout=subprocess.DEVNULL,
        timeout=5,
        check=True,
    )
    while True:
        bounded()
        if all(cast("dict[str, object]", r["metadata"])["uid"] != uid for r in get()):
            break
        time.sleep(0.15)
    log("starting-native-after-grant")
    owner = start_retired(session, old, lock_pin, deadline)
    confirm(session, *lock_pin, expected=owner, deadline=deadline)
    bounded()
    if accepted_owner is not None:
        accepted_owner(owner)
    log("native-recovery-accepted")
    return {"mode": "native", "first_migration_recovered": True}
