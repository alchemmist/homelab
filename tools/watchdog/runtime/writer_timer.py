"""Commissioned NL workload watchdog: never delegate a fault to whole-node fencing."""

import json
import os
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

from writer_cluster import identity, query
from writer_first_grant import native_fenced
from writer_once import JOURNAL, LOCK_PIN, PERMIT_PIN
from writer_postgrant import recover, require_absent_udp
from writer_prestart import KUBECONFIG, require_denial

if TYPE_CHECKING:
    from server import Watchdog


def tick(watchdog: "Watchdog") -> "dict[str, object]":
    """Verify or resume the commissioned workload writer, one timer beat at a time."""
    release = cast("dict[str, object]", json.loads((JOURNAL / "coordinator-released").read_bytes()))
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if (
        release["boot"] != boot
        or release["mode"] != "kubernetes"
        or release["phase"] != "workload-accepted"
    ):
        refusal = "No same-boot commissioned Kubernetes writer"
        raise RuntimeError(refusal)
    accepted = cast("dict[str, object]", json.loads((JOURNAL / "workload-accepted").read_bytes()))
    if (accepted["boot"], accepted["uid"], accepted["phase"]) != (
        boot,
        release["source_uid"],
        release["phase"],
    ):
        refusal = "First writer receipts disagree"
        raise RuntimeError(refusal)
    journal = JOURNAL / "timer-native-transition"
    if os.path.lexists(journal):
        from writer_timer_return import resume

        return cast("dict[str, object]", resume(watchdog, journal, boot))
    native_fenced()
    require_denial()
    k = ["kubectl", "--kubeconfig=" + KUBECONFIG, "--request-timeout=4s"]
    [pod] = cast(
        "list[dict[str, object]]",
        query(*k, "-n", "x-ui", "get", "pods", "-l", "app.kubernetes.io/name=x-ui", "-o", "json")[
            "items"
        ],
    )
    meta = cast("dict[str, object]", pod["metadata"])
    name = cast("str", meta["name"])
    uid = cast("str", meta["uid"])
    owner: tuple[str, str, int, str, int, int] = identity(name, uid, LOCK_PIN)
    witness = subprocess.run(
        ["/usr/local/sbin/homelab-vpn-fresh-tunnels"],
        timeout=15,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if identity(name, uid, LOCK_PIN) != owner:
        refusal = "Writer changed during timer observation"
        raise RuntimeError(refusal)
    if witness.returncode == 0:
        return {"mode": "kubernetes", "fresh_tunnels_verified": True}
    if witness.returncode != 1:
        refusal = "No usable tunnel observation"
        raise RuntimeError(refusal)
    require_absent_udp()

    def transfer(session: "subprocess.Popen[bytes]") -> "dict[str, object]":
        def log(phase: str) -> None:
            with (journal / phase).open("x") as out:
                json.dump({"uid": uid, "phase": phase, "boot": boot}, out)
                out.flush()
                os.fsync(out.fileno())
            sync(journal)

        journal.mkdir(mode=0o700)
        sync(JOURNAL)
        log("coordinator-locked")
        return cast(
            "dict[str, object]",
            recover(
                session,
                ["/usr/local/bin/k3s", *k],
                name,
                owner[:4],
                LOCK_PIN,
                PERMIT_PIN,
                log,
                time.monotonic() + 50,
                accepted_owner=lambda queued: receipt(
                    journal,
                    "accepted-owner",
                    {
                        "owner": queued,
                        "boot": boot,
                        "retired_uid": uid,
                        "accepted": time.monotonic(),
                    },
                ),
            ),
        )

    result = watchdog._coordinated_writer(transfer, activating=False, first=True)
    if result == {"commissioning_deferred": True}:
        return {"workload_activation_deferred": True}
    if result != {"mode": "native", "first_migration_recovered": True}:
        refusal = "Unexpected workload coordinator result"
        raise RuntimeError(refusal)
    with (journal / "coordinator-released").open("x") as out:
        out.write(boot)
        out.flush()
        os.fsync(out.fileno())
    sync(journal)
    return {"mode": "native", "fresh_tunnels_verified": True}


def receipt(directory: Path, name: str, data: "dict[str, object]") -> None:
    """Write one exclusive journal phase record and flush it to disk."""
    with (directory / name).open("x") as out:
        json.dump(data, out)
        out.flush()
        os.fsync(out.fileno())
    sync(directory)


def sync(directory: Path) -> None:
    """Make prior journal writes durable by fsyncing the directory entry."""
    fd = os.open(directory, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
