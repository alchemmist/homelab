#!/usr/bin/env python3
"""Moscow half of an expiring handoff. This helper never starts or stops a service.

Use a new private root-owned directory for each transaction. The HOME executor
must separately fence GitOps, withdraw the direct Deployment and restore the
original gated Xray template. Never reuse an expired or reverted transaction.
"""

import argparse
import errno
import fcntl
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time

RELEASE = Path("/usr/local/lib/homelab-watchdog-923148527")


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def durable_remove(p):
    p.unlink()
    fd = os.open(p.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def prepare(c, directory, relay, seconds):
    require(90 <= seconds <= 600, "refuse unbounded window")
    require(not (directory / "state").exists(), "used window")
    require(
        c.config.get("cluster_public_owner", "legacy-relay") == "legacy-relay"
        and c.config.get("verify_cni_release") is True,
        "unexpected active policy",
    )
    st = c.permit.lstat()
    require(
        st.st_uid == 0
        and stat.S_ISREG(st.st_mode)
        and not st.st_mode & 0o022
        and not os.path.lexists(c.direct_permit),
        "ambiguous baseline permit",
    )
    prior = json.loads(c.permit.read_bytes())
    require(isinstance(prior, dict), "unexpected prior permit")
    require(c.healthy(), "baseline local VPN probe failed")
    c.cni_gate("released")
    relay.atomic(
        directory / "state",
        {
            "boot": relay.boot_id(),
            "until": time.monotonic() + seconds,
            "phase": "armed",
            "prior": prior,
        },
    )


def act(action, c, d, relay):
    p = d / "state"
    state = json.loads(p.read_bytes())
    require(state["boot"] == relay.boot_id(), "boot changed")
    phase = state["phase"]

    def save(phase):
        state["phase"] = phase
        relay.atomic(p, state)

    if action == "rollback":
        require(
            time.monotonic() >= state["until"] or (d / "rollback-now").is_file(),
            "rollback not due",
        )
        if phase == "armed":
            require(
                not os.path.lexists(c.direct_permit)
                and json.loads(c.permit.read_bytes()) == state["prior"],
                "baseline no longer exclusive",
            )
            save("reverted")
            return
        require(
            phase in ("releasing", "released", "admitting", "direct", "reverting"),
            "unexpected rollback phase",
        )
        save("reverting")
        c.revoke_direct()
        end = time.monotonic() + 75
        while True:
            try:
                c._direct_sandbox_absent("")
                c.released()
                break
            except (RuntimeError, OSError) as exc:
                if isinstance(exc, OSError) and exc.errno != errno.EADDRINUSE:
                    raise
                if time.monotonic() > end:
                    raise
                time.sleep(0.5)
        require(
            not os.path.lexists(c.permit) and not os.path.lexists(c.direct_permit),
            "unexpected permit during release",
        )
        relay.atomic(c.permit, state["prior"])
        save("reverted")
        return
    require(
        time.monotonic() + 15 < state["until"] and not (d / "rollback-now").exists(),
        "window expired or reverting",
    )
    if action == "release-old":
        require(
            phase == "armed"
            and not os.path.lexists(c.direct_permit)
            and json.loads(c.permit.read_bytes()) == state["prior"],
            "old permit drift",
        )
        save("releasing")
        durable_remove(c.permit)
        save("released")
        return
    require(
        action == "admit-direct"
        and phase == "released"
        and not os.path.lexists(c.permit)
        and not os.path.lexists(c.direct_permit),
        "not exclusively released",
    )
    c.released()
    require(time.monotonic() + 10 < state["until"], "release exhausted window")
    save("admitting")
    relay.atomic(c.direct_permit, {"owner": "traefik-direct", "window": d.name})
    save("direct")


def main():
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument(
        "action", choices=["prepare", "release-old", "admit-direct", "rollback"]
    )
    a.add_argument("directory", type=Path)
    a.add_argument("--seconds", type=int, default=240)
    v = a.parse_args()
    d = v.directory
    require(
        os.geteuid() == 0
        and d.is_absolute()
        and not d.is_symlink()
        and d.stat().st_uid == 0
        and stat.S_IMODE(d.stat().st_mode) == 0o700,
        "root-only window required",
    )
    require(
        Path("/usr/local/bin/homelab-watchdog").resolve() == RELEASE / "watchdog",
        "reviewed watchdog release required",
    )
    sys.path.insert(0, str(RELEASE / "runtime"))
    import relay

    def unit(name):
        return subprocess.check_output(
            ["systemctl", "show", name, "-p", "ActiveState", "--value"],
            text=True,
            timeout=4,
        ).strip()

    os.umask(0o077)
    with (relay.ROOT / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        c = relay.Controller()
        require(
            not c.marker.exists()
            and c.state.get("mode") == "kubernetes"
            and unit(relay.AGENT) == "active"
            and unit(relay.NATIVE) == "inactive",
            "unsafe runtime mode",
        )
        require(
            all(
                unit("homelab-vpn-transit-watchdog." + s) == "inactive"
                for s in ("timer", "service")
            ),
            "watchdog not drained",
        )
        require(c.config.get("verify_cni_release") is True, "no CNI verifier")
        if v.action == "prepare":
            prepare(c, d, relay, v.seconds)
        else:
            act(v.action, c, d, relay)


if __name__ == "__main__":
    main()
