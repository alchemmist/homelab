"""Pin the single interlocked Kubernetes writer before closing its future admission."""

import hashlib
import json
import os
import re
import stat
import subprocess
import uuid
from pathlib import Path
from typing import cast

from direct_sockets import parent_owns_barrier
from writer_acceptance import DB, EXE, LOCK
from writer_permit import withdraw
from writer_prestart import CRI, IMAGE, KUBECONFIG, require_denial


def query(*args: str) -> "dict[str, object]":
    """Run one read-only k3s subcommand lookup without a shell or cache."""
    p = subprocess.run(
        ["/usr/local/bin/k3s", *args],
        capture_output=True,
        timeout=6,
        check=False,
    )
    if p.returncode:
        refusal = "Writer inspection unavailable"
        raise RuntimeError(refusal)
    return cast("dict[str, object]", json.loads(p.stdout))


def container(pod: "dict[str, object]", uid: str, *, ready: bool = True) -> str:
    """Reject a stale API projection, a different image, or the pre-migration template."""
    meta = cast("dict[str, object]", pod["metadata"])
    spec = cast("dict[str, object]", pod["spec"])
    status = cast("dict[str, object]", pod["status"])
    command = [
        "/bin/sh",
        "-ec",
        "until test -f /run/vpn-owner/cluster &&"
        " test -f /run/vpn-owner/writer-cluster; do sleep 0.2; done;"
        " exec /writer-gate cluster",
        "--",
    ]
    containers = cast("list[dict[str, object]]", spec["containers"])
    primary = containers[0]
    if not (
        str(uuid.UUID(uid)) == uid == meta["uid"]
        and meta["namespace"] == "x-ui"
        and not meta.get("deletionTimestamp")
        and spec["nodeName"] == "socrat-2"
        and len(containers) == 1
        and primary["name"] == "primary"
        and primary["image"] == IMAGE
        and primary.get("command") == command
        and not primary.get("args")
    ):
        refusal = "Not the commissioned writer Pod"
        raise RuntimeError(refusal)
    [c] = cast("list[dict[str, object]]", status["containerStatuses"])
    cid = cast("str", c["containerID"]).removeprefix("containerd://")
    if not (
        c["containerID"] == "containerd://" + cid
        and re.fullmatch("[a-f0-9]{64}", cid)
        and c["name"] == "primary"
        and c["ready"] is ready
        and "running" in cast("dict[str, object]", c["state"])
    ):
        refusal = "No confirmed running Pod writer"
        raise RuntimeError(refusal)
    return cid


def identity(name: str, uid: str, pin: "tuple[int, int]") -> "tuple[str, str, int, str, int, int]":
    """Bind the named Pod to its container, lifetime lock inode and mounted database."""
    if not re.fullmatch(r"x-ui-[a-z0-9]+-[a-z0-9]+", name):
        refusal = "Invalid primary Pod name"
        raise ValueError(refusal)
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
    s = cast("dict[str, object]", record["status"])
    pid = int(cast("str", cast("dict[str, object]", record["info"])["pid"]))
    if not (
        pid > 1
        and s["id"] == cid
        and s["state"] == "CONTAINER_RUNNING"
        and cast("dict[str, object]", s["labels"])["io.kubernetes.pod.uid"] == uid
        and cast("dict[str, object]", s["metadata"])["name"] == "primary"
    ):
        refusal = "API/CRI writer identity mismatch"
        raise RuntimeError(refusal)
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
        refusal = "Pod does not hold commissioned database and lock"
        raise RuntimeError(refusal)
    with EXE.open("rb") as expected, (proc / "exe").open("rb") as actual:
        if (
            hashlib.file_digest(actual, "sha256").digest()
            != hashlib.file_digest(expected, "sha256").digest()
        ):
            refusal = "Unexpected Pod writer executable"
            raise RuntimeError(refusal)
    return uid, cid, pid, start, db.st_dev, db.st_ino


def close_cluster_admission(
    session: "subprocess.Popen[bytes]",
    name: str,
    uid: str,
    lock_pin: "tuple[int, int]",
    permit_pin: "tuple[int, int]",
) -> "tuple[str, str, int, str, int, int]":
    """Under the node mutex and live coordinator, bind withdrawal to an exact owner."""
    before = identity(name, uid, lock_pin)

    def unchanged() -> None:
        require_denial()
        if identity(name, uid, lock_pin) != before:
            refusal = "Writer changed before permit withdrawal"
            raise RuntimeError(refusal)

    withdraw(session, permit_pin, unchanged)
    return before
