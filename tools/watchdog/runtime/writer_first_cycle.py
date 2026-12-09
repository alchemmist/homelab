"""One-shot NL commissioning under an existing node mutex and durable SSH claim."""

import json
import os
import stat
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

from writer_acceptance import DB, confirm
from writer_argo import POLICY, REVISION, submit
from writer_cluster import query
from writer_first_grant import TunnelRejectedError, accept, grant, native_fenced, waiter
from writer_permit import HELD, OWNER, require_closed
from writer_postgrant import recover
from writer_prestart import CRI, IMAGE, KUBECONFIG, require_denial

if TYPE_CHECKING:
    from collections.abc import Callable


def recover_before_grant(
    session: "subprocess.Popen[bytes]",
    old: "dict[str, object]",
    lock_pin: "tuple[int, int]",
    permit_pin: "tuple[int, int]",
    journal: Path,
    deadline: float,
) -> "dict[str, object]":
    """Recover only before publication, never after an unknown grant or API write."""
    from writer_native_admission import start_retired

    phases = {p.name for p in journal.iterdir()}
    if phases != {
        "submitting-fence",
        "submitting-replace",
        "replace-submitted",
        "recovering-before-grant",
    }:
        refusal = "Ambiguous first migration; do not start recovery"
        raise RuntimeError(refusal)
    native_fenced()
    require_closed()
    pin = (OWNER / HELD).lstat()
    if not (
        (pin.st_dev, pin.st_ino) == permit_pin
        and pin.st_mode == stat.S_IFREG | 0o444
        and pin.st_uid == 0
        and pin.st_nlink == 1
    ):
        refusal = "Cannot prove continuously held writer permit"
        raise RuntimeError(refusal)
    if session.poll() is not None or time.monotonic() >= deadline:
        refusal = "No recovery budget or coordinator"
        raise RuntimeError(refusal)
    owner = start_retired(session, old, lock_pin, deadline)
    confirm(session, *lock_pin, expected=owner, deadline=deadline)
    return {"mode": "native", "first_migration_recovered": True}


def first_cycle(
    session: "subprocess.Popen[bytes]",
    k: "list[str]",
    old: "dict[str, object]",
    lock_pin: "tuple[int, int]",
    permit_pin: "tuple[int, int]",
    journal: Path,
    check_source: "Callable[[dict[str, object]], object]",
    check_recovery: "Callable[[], object]",
) -> "dict[str, object]":
    """Never reissue an uncertain Argo write; leave journal and claim for inspection."""

    def held() -> None:
        if session.poll() is not None:
            refusal = "Lost first migration coordinator"
            raise RuntimeError(refusal)
        native_fenced()

    def get(*args: str) -> "dict[str, object]":
        loaded = json.loads(subprocess.check_output([*k, *args, "-o", "json"], timeout=5))
        return cast("dict[str, object]", loaded)

    def log(phase: str) -> None:
        path = journal / phase
        with path.open("x") as out:
            json.dump(
                {
                    "phase": phase,
                    "boot": old["boot"],
                    "uid": old["uid"],
                    "monotonic": time.monotonic(),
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

    def once_before_withdrawal() -> None:
        held()
        check_source(old)
        check_recovery()
        held()

    once_before_withdrawal()
    journal.mkdir(mode=0o700, exist_ok=False)
    fd = os.open(journal.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    log("submitting-fence")
    submit(k, "fence", session, once_before_withdrawal)
    limit = time.monotonic() + 35
    while time.monotonic() < limit:
        held()
        app = get("-n", "argocd", "get", "application.argoproj.io", "x-ui")
        status = cast("dict[str, object]", app["status"])
        op = cast("dict[str, object]", status["operationState"])
        r = cast("dict[str, object]", op.get("syncResult", {}))
        applied = {
            (x.get("group", ""), x["kind"], x["name"])
            for x in cast("list[dict[str, object]]", r.get("resources", []))
        }
        if (
            not app.get("operation")
            and op["phase"] == "Succeeded"
            and r.get("revision") == REVISION
            and applied == set(POLICY)
        ):
            break
        time.sleep(0.2)
    else:
        refusal = "No confirmed fence receipt"
        raise RuntimeError(refusal)

    def replace_allowed() -> None:
        once_before_withdrawal()
        require_denial()
        held()

    replace_allowed()
    log("submitting-replace")
    start = time.monotonic()
    decision = start + 30
    submit(k, "replace", session, replace_allowed)
    log("replace-submitted")
    meta: dict[str, object] = {}
    while time.monotonic() < decision:
        held()
        rows = cast(
            "list[dict[str, object]]",
            get("-n", "x-ui", "get", "pods", "-l", "app.kubernetes.io/name=x-ui")["items"],
        )
        if len(rows) == 1:
            row = rows[0]
            row_meta = cast("dict[str, object]", row["metadata"])
            row_status = cast("dict[str, object]", row.get("status", {}))
            containers = cast(
                "list[dict[str, object]]",
                row_status.get("containerStatuses", [{}]),
            )
            first_status = containers[0]
            state = cast("dict[str, object]", first_status.get("state", {}))
            if row_meta["uid"] != old["uid"] and state.get("running"):
                meta = row_meta
                pinned = waiter(cast("str", meta["uid"]))
                break
        time.sleep(0.15)
    else:
        log("recovering-before-grant")
        result = recover_before_grant(session, old, lock_pin, permit_pin, journal, start + 55)
        log("native-recovery-accepted")
        return result
    log("granting-once")
    grant(session, old, pinned, lock_pin, permit_pin, decision_deadline=decision)
    while time.monotonic() < decision:
        held()
        row = get("-n", "x-ui", "get", "pod", cast("str", meta["name"]))
        row_status = cast("dict[str, object]", row["status"])
        s = cast("list[dict[str, object]]", row_status["containerStatuses"])[0]
        if (
            cast("dict[str, object]", row["metadata"])["uid"] != pinned[0]
            or s.get("containerID") != "containerd://" + pinned[1]
        ):
            refusal = "Granted Pod changed"
            raise RuntimeError(refusal)
        if s.get("ready") is True:
            break
        time.sleep(0.15)
    else:
        refusal = "Granted Pod not Ready inside decision budget"
        raise RuntimeError(refusal)
    try:
        accept(session, cast("str", meta["name"]), pinned, lock_pin, decision_deadline=decision)
    except TunnelRejectedError:
        log("wire-not-accepted")
        return cast(
            "dict[str, object]",
            recover(
                session,
                k,
                cast("str", meta["name"]),
                pinned,
                lock_pin,
                permit_pin,
                log,
                start + 55,
            ),
        )
    held()
    log("workload-accepted")
    return {"mode": "kubernetes", "warm_return": True}


def commissioned_source(old: "dict[str, object]") -> None:
    """Revalidate the pinned pre-migration writer, not a rescheduled lookalike."""
    if old["boot"] != Path("/proc/sys/kernel/random/boot_id").read_text().strip():
        refusal = "Source boot changed"
        raise RuntimeError(refusal)
    rows = query(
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
    )
    [p] = cast("list[dict[str, object]]", rows["items"])
    spec = cast("dict[str, object]", p["spec"])
    [c] = cast("list[dict[str, object]]", spec["containers"])
    [s] = cast(
        "list[dict[str, object]]",
        cast("dict[str, object]", p["status"])["containerStatuses"],
    )
    meta = cast("dict[str, object]", p["metadata"])
    cid = cast("str", old["cid"])
    pid = cast("int", old["pid"])
    proc = Path("/proc", str(pid))
    if not (
        meta["uid"] == old["uid"]
        and not meta.get("deletionTimestamp")
        and spec["nodeName"] == "socrat-2"
        and c["name"] == "primary"
        and c["image"] == IMAGE
        and c.get("command")
        == [
            "/bin/sh",
            "-ec",
            "until test -f /run/vpn-owner/cluster; do sleep 0.2; done;"
            " exec /app/DockerEntrypoint.sh",
            "--",
        ]
        and s["ready"] is True
        and s["containerID"] == "containerd://" + cid
    ):
        refusal = "Serving legacy Pod changed"
        raise RuntimeError(refusal)
    cri = query("crictl", "--config=" + CRI, "inspect", cid)
    cs = cast("dict[str, object]", cri["status"])

    def current_start() -> str:
        return (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]

    db = DB.stat()
    if not (
        pid > 1
        and current_start() == old["start"]
        and cs["id"] == cid
        and cs["state"] == "CONTAINER_RUNNING"
        and cast("dict[str, object]", cri["info"])["pid"] == pid
        and cast("dict[str, object]", cs["labels"])["io.kubernetes.pod.uid"] == old["uid"]
        and (proc / "comm").read_text().strip() == "x-ui"
        and cid in (proc / "cgroup").read_text()
        and os.path.samestat((proc / "root/etc/x-ui/x-ui.db").stat(), db)
        and any(os.path.samestat(f.stat(), db) for f in (proc / "fd").iterdir())
        and current_start() == old["start"]
    ):
        refusal = "Serving legacy process changed"
        raise RuntimeError(refusal)
