#!/usr/bin/env python3
"""One-shot same-boot return from accepted Moscow native to coordinated direct.

Never repair an ambiguous handoff, delete a claim, start a unit directly, or
retry. The caller must fence competing reconciliation and arrange a separate
management session. No API credentials, VPN profiles or network config.
"""

from __future__ import annotations

import argparse
import fcntl
import importlib
import json
import os
import pathlib
import subprocess
import sys
import time
from typing import TYPE_CHECKING, Protocol, cast

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import IO

    from tools.watchdog.runtime.relay import Controller

RELEASE = pathlib.Path("/usr/local/lib/homelab-watchdog-6531d9e8e")
ROOT = pathlib.Path("/run/homelab-direct-native-window")


class RelayApi(Protocol):
    """Attribute surface of the deployed relay runtime module."""

    ROOT: pathlib.Path
    AGENT: str
    NATIVE: str
    boot_id: Callable[[], str]
    active: Callable[[str], bool]
    Controller: Callable[[], Controller]


def require(value: object, message: str) -> None:
    """Abort the one-shot return unless its reviewed precondition holds."""
    if not value:
        raise RuntimeError(message)


def resource_gate(mem_kib: int, disk_bytes: int, load: float, cpus: int) -> None:
    """Reject the cold return unless host resources match the controller limits."""
    require(mem_kib >= 256 * 1024, "insufficient available memory for cold return")
    require(disk_bytes >= 2 * 1024**3, "insufficient available disk for cold return")
    require(0 <= load <= cpus and cpus > 0, "load exceeds cold return limit")


def return_preflight(c: Controller, relay: RelayApi) -> None:
    """Read the same host limits the pinned controller uses after native activation."""
    c.prerequisites()
    require(c.hostport_owner() and c.direct_owner(), "not direct-owner policy")
    output = subprocess.check_output(
        ["systemctl", "show", relay.AGENT, "--value", "-p", "ExecCondition"],
        text=True,
        timeout=5,
    )
    require(
        output.count("argv[]=") == 1
        and "argv[]=/usr/local/bin/homelab-watchdog relay agent-allowed ;" in output,
        "unexpected worker boot condition",
    )
    available = int(
        next(
            line.split()[1]
            for line in pathlib.Path("/proc/meminfo").read_text().splitlines()
            if line.startswith("MemAvailable:") and line.endswith(" kB")
        )
    )
    disk = os.statvfs("/var/lib/rancher/k3s")
    resource_gate(
        available,
        disk.f_bavail * disk.f_frsize,
        os.getloadavg()[0],
        os.cpu_count() or 1,
    )


def execute(c: Controller, relay: RelayApi, ticket: dict[str, object], now: float) -> str:
    """Run the fenced warm return or report an already-direct host.

    c.warm_return covers durable coordinator, prerequisites,
    release/claim and witness.
    """
    boot = ticket["boot"]
    due = ticket["due"]
    armed = ticket["armed_ns"]
    if not isinstance(boot, str) or not isinstance(due, (float, int)) or not isinstance(armed, int):
        interval_reason = "wrong boot or deadline interval"
        raise TypeError(interval_reason)
    require(
        boot == relay.boot_id() and due <= now <= due + 60,
        "wrong boot or deadline interval",
    )
    require(c.hostport_owner() and c.direct_owner(), "not coordinated direct policy")
    require(not os.path.lexists(c.permit), "legacy permit present")
    if c.state["mode"] == "kubernetes" and not os.path.lexists(c.marker):
        require(
            c.direct_permit.is_file() and not c.direct_permit.is_symlink(),
            "missing direct permit",
        )
        c.hostport_status()
        return "already-direct"
    require(ticket.get("purpose") == "return", "observation ticket cannot change ownership")
    require(
        c.state["mode"] == "native"
        and c.marker.is_file()
        and not c.marker.is_symlink()
        and not os.path.lexists(c.direct_permit),
        "ambiguous owner; inspect",
    )
    require(relay.active(relay.NATIVE) and not relay.active(relay.AGENT), "unexpected units")
    require(c.marker.stat().st_mtime_ns >= armed, "marker predates this window")
    require(not relay.active("homelab-vpn-transit-watchdog.timer"), "timer not fenced")
    require(not relay.active("homelab-vpn-transit-watchdog.service"), "watchdog not drained")
    c.warm_return()
    require(
        c.state["mode"] == "kubernetes" and not os.path.lexists(c.marker),
        "return deferred; inspect",
    )
    c.hostport_status()
    return "direct-return-verified"


def acquire(lock: IO[str], *, observe: bool) -> None:
    """Take the tick lock once, waiting only for the read-only rehearsal.

    The read-only rehearsal is the only path that shares the tree
    with a running scheduled tick; ownership changes are never
    waited on or retried when the real deadline finds a busy lock.
    """
    until = time.monotonic() + (8 if observe else 0)
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if time.monotonic() >= until:
                raise
            time.sleep(0.2)


def main() -> None:
    """Prepare or fire the reviewed one-shot native return window.

    Ticket creation refuses a prior or concurrent window, including
    a consumed ticket.
    """
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "action",
        choices=["prepare", "fire", "prepare-observe", "fire-observe", "preflight"],
    )
    args = p.parse_args()
    require(
        os.geteuid() == 0 and os.uname().nodename == "socrat-4",
        "wrong host or privilege",
    )
    require(
        pathlib.Path("/usr/local/bin/homelab-watchdog").resolve() == RELEASE / "watchdog",
        "release drift",
    )
    sys.path.insert(0, str(RELEASE / "runtime"))
    relay = cast("RelayApi", importlib.import_module("relay"))
    observe = args.action.endswith("-observe")
    root = ROOT.with_name(ROOT.name + "-observe") if observe else ROOT
    purpose = "observe" if observe else "return"
    os.umask(0o077)
    with (relay.ROOT / "lock").open("a") as lock:
        acquire(lock, observe=observe or args.action == "preflight")
        c = relay.Controller()
        if args.action == "preflight":
            return_preflight(c, relay)
            print("return-prerequisites-pass")
            return
        ticket = root / "ticket"
        if args.action.startswith("prepare"):
            require(
                c.direct_owner()
                and c.hostport_owner()
                and c.state["mode"] == "kubernetes"
                and not os.path.lexists(c.marker)
                and not os.path.lexists(c.permit)
                and c.direct_permit.is_file()
                and not c.direct_permit.is_symlink(),
                "not direct baseline",
            )
            if observe:
                c.prerequisites()
            else:
                return_preflight(c, relay)
            c.hostport_status()
            root.mkdir(mode=0o700)
            ticket.write_text(
                json.dumps(
                    {
                        "boot": relay.boot_id(),
                        "purpose": purpose,
                        "due": time.monotonic() + (8 if observe else 240),
                        "armed_ns": time.time_ns(),
                    }
                )
            )
        else:
            require(
                not root.is_symlink()
                and root.stat().st_uid == 0
                and root.stat().st_mode & 0o077 == 0,
                "unsafe ticket directory",
            )
            data = json.loads(ticket.read_text())
            require(data.get("purpose") == purpose, "wrong ticket purpose")
            with (root / "consumed").open("x"):
                print(execute(c, relay, data, time.monotonic()))


if __name__ == "__main__":
    main()
