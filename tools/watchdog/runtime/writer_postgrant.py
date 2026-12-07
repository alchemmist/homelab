"""Bounded recovery only for a proven local tunnel listener loss on the granted Pod."""

import json
import subprocess
import time
from pathlib import Path

from writer_acceptance import confirm
from writer_cluster import identity, query
from writer_first_grant import native_fenced
from writer_native_admission import start_retired
from writer_permit import withdraw
from writer_prestart import CRI, require_denial


def require_absent_udp():
    """An external error alone, a failed census or one responding protocol is insufficient."""
    for port in (32085, 32086):
        rows = subprocess.check_output(
            ["/usr/bin/ss", "-Hlnu", "sport", "=", ":" + str(port)],
            text=True,
            timeout=2,
        )
        if rows.strip():
            raise RuntimeError(
                "Cannot attribute dual-tunnel failure to absent NL listeners"
            )


def recover(
    session,
    k,
    name,
    pinned,
    lock_pin,
    permit_pin,
    log,
    deadline,
    *,
    accepted_owner=None,
):
    """Hold future starts closed, delete exactly once and only start native after exit."""
    uid, cid, pid, start = pinned

    def bounded():
        if session.poll() is not None or time.monotonic() >= deadline:
            raise RuntimeError("No post-grant recovery budget or coordinator")

    def evidence():
        bounded()
        native_fenced()
        require_denial()
        require_absent_udp()
        if identity(name, uid, lock_pin)[:4] != pinned:
            raise RuntimeError("Granted writer no longer identified")
        bounded()

    evidence()
    rows = query("crictl", "--config=" + CRI, "ps", "-o", "json")["containers"]
    [row] = [
        c
        for c in rows
        if c["id"] == cid and c["labels"]["io.kubernetes.pod.uid"] == uid
    ]
    old = dict(
        uid=uid,
        cid=cid,
        pid=pid,
        start=start,
        sid=row["podSandboxId"],
        boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
    )

    def get():
        return json.loads(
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
        )["items"]

    [pod] = get()
    meta = pod["metadata"]
    if meta["uid"] != uid or meta["name"] != name or meta.get("deletionTimestamp"):
        raise RuntimeError("Pod changed before recovery")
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
        if all(r["metadata"]["uid"] != uid for r in get()):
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
