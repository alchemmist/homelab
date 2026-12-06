"""Pin the single interlocked Kubernetes writer before closing its future admission."""

import hashlib
import json
import os
import re
import stat
import subprocess
import uuid
from pathlib import Path

from direct_sockets import parent_owns_barrier
from writer_acceptance import DB, EXE, LOCK
from writer_permit import withdraw
from writer_prestart import CRI, IMAGE, KUBECONFIG, require_denial


def query(*args):
    p = subprocess.run(
        ["/usr/local/bin/k3s", *args], capture_output=True, timeout=6, check=False
    )
    if p.returncode:
        raise RuntimeError("Writer inspection unavailable")
    return json.loads(p.stdout)


def container(pod, uid, *, ready=True):
    """Reject a stale API projection, a different image, or the pre-migration template."""
    meta = pod["metadata"]
    spec = pod["spec"]
    status = pod["status"]
    command = [
        "/bin/sh",
        "-ec",
        "until test -f /run/vpn-owner/cluster && test -f /run/vpn-owner/writer-cluster; do sleep 0.2; done; exec /writer-gate cluster",
        "--",
    ]
    if not (
        str(uuid.UUID(uid)) == uid == meta["uid"]
        and meta["namespace"] == "x-ui"
        and not meta.get("deletionTimestamp")
        and spec["nodeName"] == "socrat-2"
        and len(spec["containers"]) == 1
        and spec["containers"][0]["name"] == "primary"
        and spec["containers"][0]["image"] == IMAGE
        and spec["containers"][0].get("command") == command
        and not spec["containers"][0].get("args")
    ):
        raise RuntimeError("Not the commissioned writer Pod")
    [c] = status["containerStatuses"]
    cid = c["containerID"].removeprefix("containerd://")
    if not (
        c["containerID"] == "containerd://" + cid
        and re.fullmatch("[a-f0-9]{64}", cid)
        and c["name"] == "primary"
        and c["ready"] is ready
        and "running" in c["state"]
    ):
        raise RuntimeError("No confirmed running Pod writer")
    return cid


def identity(name, uid, pin):
    if not re.fullmatch(r"x-ui-[a-z0-9]+-[a-z0-9]+", name):
        raise ValueError("Invalid primary Pod name")
    pod = query(
        "kubectl",
        "--kubeconfig=" + KUBECONFIG,
        "--request-timeout=4s",
        "get",
        "--raw",
        "/api/v1/namespaces/x-ui/pods/" + name,
    )
    cid = container(pod, uid)
    record = query("crictl", "--config=" + CRI, "inspect", cid)
    s = record["status"]
    pid = int(record["info"]["pid"])
    if not (
        pid > 1
        and s["id"] == cid
        and s["state"] == "CONTAINER_RUNNING"
        and s["labels"]["io.kubernetes.pod.uid"] == uid
        and s["metadata"]["name"] == "primary"
    ):
        raise RuntimeError("API/CRI writer identity mismatch")
    proc = Path("/proc", str(pid))
    start = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
    lk = LOCK.lstat()
    db = DB.lstat()
    if not (
        lk.st_mode == stat.S_IFREG | 0o444
        and lk.st_nlink == 1
        and lk.st_uid == 0
        and (lk.st_dev, lk.st_ino) == pin
        and os.path.samestat((proc / "root/run/vpn-owner/writer.lock").stat(), lk)
        and os.path.samestat((proc / "root/etc/x-ui/x-ui.db").stat(), db)
        and parent_owns_barrier(Path("/proc/locks").read_text().splitlines(), pid, *pin)
        and any(os.path.samestat(f.stat(), db) for f in (proc / "fd").iterdir())
    ):
        raise RuntimeError("Pod does not hold commissioned database and lock")
    with EXE.open("rb") as expected, (proc / "exe").open("rb") as actual:
        if (
            hashlib.file_digest(actual, "sha256").digest()
            != hashlib.file_digest(expected, "sha256").digest()
        ):
            raise RuntimeError("Unexpected Pod writer executable")
    return uid, cid, pid, start, db.st_dev, db.st_ino


def close_cluster_admission(session, name, uid, lock_pin, permit_pin):
    """Under the node mutex and live coordinator, bind withdrawal to an exact owner."""
    before = identity(name, uid, lock_pin)

    def unchanged():
        require_denial()
        if identity(name, uid, lock_pin) != before:
            raise RuntimeError("Writer changed before permit withdrawal")

    withdraw(session, permit_pin, unchanged)
    return before
