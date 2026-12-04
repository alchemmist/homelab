#!/usr/bin/env python3
"""One-shot same-boot return from accepted Moscow native to coordinated direct.

Never repair an ambiguous handoff, delete a claim, start a unit directly, or
retry. The caller must fence competing reconciliation and arrange a separate
management session. No API credentials, VPN profiles or network config.
"""

import argparse
import fcntl
import json
import os
import pathlib
import sys
import time

RELEASE = pathlib.Path("/usr/local/lib/homelab-watchdog-923148527")
ROOT = pathlib.Path("/run/homelab-direct-native-window")


def require(value, message):
    if not value:
        raise RuntimeError(message)


def execute(c, relay, ticket, now):
    require(
        ticket["boot"] == relay.boot_id()
        and ticket["due"] <= now <= ticket["due"] + 60,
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
    require(
        ticket.get("purpose") == "return", "observation ticket cannot change ownership"
    )
    require(
        c.state["mode"] == "native"
        and c.marker.is_file()
        and not c.marker.is_symlink()
        and not os.path.lexists(c.direct_permit),
        "ambiguous owner; inspect",
    )
    require(
        relay.active(relay.NATIVE) and not relay.active(relay.AGENT), "unexpected units"
    )
    require(
        c.marker.stat().st_mtime_ns >= ticket["armed_ns"], "marker predates this window"
    )
    require(not relay.active("homelab-vpn-transit-watchdog.timer"), "timer not fenced")
    require(
        not relay.active("homelab-vpn-transit-watchdog.service"), "watchdog not drained"
    )
    c.warm_return()  # existing durable coordinator, prerequisites, release/claim and external witness
    require(
        c.state["mode"] == "kubernetes" and not os.path.lexists(c.marker),
        "return deferred; inspect",
    )
    c.hostport_status()
    return "direct-return-verified"


def acquire(lock, *, observe):
    # Only the read-only rehearsal shares the tree with a running scheduled tick.
    # Never wait or retry ownership changes when the real deadline finds a busy lock.
    until = time.monotonic() + (8 if observe else 0)
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= until:
                raise
            time.sleep(0.2)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "action", choices=["prepare", "fire", "prepare-observe", "fire-observe"]
    )
    args = p.parse_args()
    require(
        os.geteuid() == 0 and os.uname().nodename == "socrat-4",
        "wrong host or privilege",
    )
    require(
        pathlib.Path("/usr/local/bin/homelab-watchdog").resolve()
        == RELEASE / "watchdog",
        "release drift",
    )
    sys.path.insert(0, str(RELEASE / "runtime"))
    import relay

    observe = args.action.endswith("-observe")
    root = ROOT.with_name(ROOT.name + "-observe") if observe else ROOT
    purpose = "observe" if observe else "return"
    os.umask(0o077)
    with (relay.ROOT / "lock").open("a") as lock:
        acquire(lock, observe=observe)
        c = relay.Controller()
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
            c.prerequisites()
            c.hostport_status()
            root.mkdir(
                mode=0o700
            )  # refuses prior or concurrent window, including consumed ticket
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
