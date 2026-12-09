"""One-shot NL commissioning under an existing node mutex and durable SSH claim."""

import json
import os
import subprocess
import time

from writer_argo import POLICY, REVISION, submit
from writer_first_grant import TunnelRejectedError, accept, grant, native_fenced, waiter
from writer_prestart import require_denial


def recover_before_grant(session, old, lock_pin, permit_pin, journal, deadline):
    """Recover only before publication, never after an unknown grant or API write."""
    import stat
    from writer_permit import OWNER, HELD, require_closed
    from writer_native_admission import start_retired
    from writer_acceptance import confirm

    phases = {p.name for p in journal.iterdir()}
    if phases != {
        "submitting-fence",
        "submitting-replace",
        "replace-submitted",
        "recovering-before-grant",
    }:
        raise RuntimeError("Ambiguous first migration; do not start recovery")
    native_fenced()
    require_closed()
    pin = (OWNER / HELD).lstat()
    if not (
        (pin.st_dev, pin.st_ino) == permit_pin
        and pin.st_mode == stat.S_IFREG | 0o444
        and pin.st_uid == 0
        and pin.st_nlink == 1
    ):
        raise RuntimeError("Cannot prove continuously held writer permit")
    if session.poll() is not None or time.monotonic() >= deadline:
        raise RuntimeError("No recovery budget or coordinator")
    owner = start_retired(session, old, lock_pin, deadline)
    confirm(session, *lock_pin, expected=owner, deadline=deadline)
    return {"mode": "native", "first_migration_recovered": True}


def first_cycle(
    session, k, old, lock_pin, permit_pin, journal, check_source, check_recovery
):
    """Never reissue an uncertain Argo write; leave journal and claim for inspection."""

    def held():
        if session.poll() is not None:
            raise RuntimeError("Lost first migration coordinator")
        native_fenced()

    def get(*args):
        return json.loads(subprocess.check_output([*k, *args, "-o", "json"], timeout=5))

    def log(phase):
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

    def once_before_withdrawal():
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
        op = app["status"]["operationState"]
        r = op.get("syncResult", {})
        applied = {
            (x.get("group", ""), x["kind"], x["name"]) for x in r.get("resources", [])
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
        raise RuntimeError("No confirmed fence receipt")

    def replace_allowed():
        once_before_withdrawal()
        require_denial()
        held()

    replace_allowed()
    log("submitting-replace")
    start = time.monotonic()
    decision = start + 30
    submit(k, "replace", session, replace_allowed)
    log("replace-submitted")
    while time.monotonic() < decision:
        held()
        rows = get("-n", "x-ui", "get", "pods", "-l", "app.kubernetes.io/name=x-ui")[
            "items"
        ]
        if (
            len(rows) == 1
            and rows[0]["metadata"]["uid"] != old["uid"]
            and rows[0]
            .get("status", {})
            .get("containerStatuses", [{}])[0]
            .get("state", {})
            .get("running")
        ):
            meta = rows[0]["metadata"]
            pinned = waiter(meta["uid"])
            break
        time.sleep(0.15)
    else:
        log("recovering-before-grant")
        result = recover_before_grant(
            session, old, lock_pin, permit_pin, journal, start + 55
        )
        log("native-recovery-accepted")
        return result
    log("granting-once")
    grant(session, old, pinned, lock_pin, permit_pin, decision_deadline=decision)
    while time.monotonic() < decision:
        held()
        row = get("-n", "x-ui", "get", "pod", meta["name"])
        s = row["status"]["containerStatuses"][0]
        if (
            row["metadata"]["uid"] != pinned[0]
            or s.get("containerID") != "containerd://" + pinned[1]
        ):
            raise RuntimeError("Granted Pod changed")
        if s.get("ready") is True:
            break
        time.sleep(0.15)
    else:
        raise RuntimeError("Granted Pod not Ready inside decision budget")
    try:
        accept(session, meta["name"], pinned, lock_pin, decision_deadline=decision)
    except TunnelRejectedError:
        from writer_postgrant import recover

        log("wire-not-accepted")
        return recover(
            session, k, meta["name"], pinned, lock_pin, permit_pin, log, start + 55
        )
    held()
    log("workload-accepted")
    return {"mode": "kubernetes", "warm_return": True}


def commissioned_source(old):
    """Revalidate the pinned pre-migration writer, not a rescheduled lookalike."""
    from pathlib import Path
    from writer_cluster import query
    from writer_prestart import CRI, KUBECONFIG, IMAGE
    from writer_acceptance import DB

    if old["boot"] != Path("/proc/sys/kernel/random/boot_id").read_text().strip():
        raise RuntimeError("Source boot changed")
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
    [p] = rows["items"]
    [c] = p["spec"]["containers"]
    [s] = p["status"]["containerStatuses"]
    meta = p["metadata"]
    cid = old["cid"]
    pid = old["pid"]
    proc = Path("/proc", str(pid))
    if not (
        meta["uid"] == old["uid"]
        and not meta.get("deletionTimestamp")
        and p["spec"]["nodeName"] == "socrat-2"
        and c["name"] == "primary"
        and c["image"] == IMAGE
        and c.get("command")
        == [
            "/bin/sh",
            "-ec",
            "until test -f /run/vpn-owner/cluster; do sleep 0.2; done; exec /app/DockerEntrypoint.sh",
            "--",
        ]
        and s["ready"] is True
        and s["containerID"] == "containerd://" + cid
    ):
        raise RuntimeError("Serving legacy Pod changed")
    cri = query("crictl", "--config=" + CRI, "inspect", cid)
    cs = cri["status"]
    start = lambda: (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
    db = DB.stat()
    if not (
        pid > 1
        and start() == old["start"]
        and cs["id"] == cid
        and cs["state"] == "CONTAINER_RUNNING"
        and int(cri["info"]["pid"]) == pid
        and cs["labels"]["io.kubernetes.pod.uid"] == old["uid"]
        and (proc / "comm").read_text().strip() == "x-ui"
        and cid in (proc / "cgroup").read_text()
        and os.path.samestat((proc / "root/etc/x-ui/x-ui.db").stat(), db)
        and any(os.path.samestat(f.stat(), db) for f in (proc / "fd").iterdir())
        and start() == old["start"]
    ):
        raise RuntimeError("Serving legacy process changed")
