"""Commissioned NL workload watchdog: never delegate a fault to whole-node fencing."""

import json
import os
import subprocess
import time
from pathlib import Path

from writer_cluster import identity, query
from writer_first_grant import native_fenced
from writer_once import JOURNAL, LOCK_PIN, PERMIT_PIN
from writer_postgrant import recover, require_absent_udp
from writer_prestart import KUBECONFIG, require_denial


def tick(watchdog):
    release = json.loads((JOURNAL / "coordinator-released").read_bytes())
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if (
        release["boot"] != boot
        or release["mode"] != "kubernetes"
        or release["phase"] != "workload-accepted"
    ):
        raise RuntimeError("No same-boot commissioned Kubernetes writer")
    accepted = json.loads((JOURNAL / "workload-accepted").read_bytes())
    if (accepted["boot"], accepted["uid"], accepted["phase"]) != (
        boot,
        release["source_uid"],
        release["phase"],
    ):
        raise RuntimeError("First writer receipts disagree")
    journal = JOURNAL / "timer-native-transition"
    if os.path.lexists(journal):
        from writer_timer_return import resume

        return resume(watchdog, journal, boot)
    native_fenced()
    require_denial()
    k = ["kubectl", "--kubeconfig=" + KUBECONFIG, "--request-timeout=4s"]
    [pod] = query(
        *k,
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
    name = meta["name"]
    uid = meta["uid"]
    owner = identity(name, uid, LOCK_PIN)
    witness = subprocess.run(
        ["/usr/local/sbin/homelab-vpn-fresh-tunnels"],
        timeout=15,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if identity(name, uid, LOCK_PIN) != owner:
        raise RuntimeError("Writer changed during timer observation")
    if witness.returncode == 0:
        return {"mode": "kubernetes", "fresh_tunnels_verified": True}
    if witness.returncode != 1:
        raise RuntimeError("No usable tunnel observation")
    require_absent_udp()

    def transfer(session):
        def log(phase):
            with (journal / phase).open("x") as out:
                json.dump({"uid": uid, "phase": phase, "boot": boot}, out)
                out.flush()
                os.fsync(out.fileno())
            sync(journal)

        journal.mkdir(mode=0o700)
        sync(JOURNAL)
        log("coordinator-locked")
        return recover(
            session,
            ["/usr/local/bin/k3s", *k],
            name,
            owner[:4],
            LOCK_PIN,
            PERMIT_PIN,
            log,
            time.monotonic() + 50,
            accepted_owner=lambda owner: receipt(
                journal,
                "accepted-owner",
                {
                    "owner": owner,
                    "boot": boot,
                    "retired_uid": uid,
                    "accepted": time.monotonic(),
                },
            ),
        )

    result = watchdog._coordinated_writer(transfer, activating=False, first=True)
    if result == {"commissioning_deferred": True}:
        return {"workload_activation_deferred": True}
    if result != {"mode": "native", "first_migration_recovered": True}:
        raise RuntimeError("Unexpected workload coordinator result")
    with (journal / "coordinator-released").open("x") as out:
        out.write(boot)
        out.flush()
        os.fsync(out.fileno())
    sync(journal)
    return {"mode": "native", "fresh_tunnels_verified": True}


def receipt(directory, name, data):
    with (directory / name).open("x") as out:
        json.dump(data, out)
        out.flush()
        os.fsync(out.fileno())
    sync(directory)


def sync(directory):
    fd = os.open(directory, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
