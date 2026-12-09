#!/usr/bin/env python3
"""Inspect an unsolicited direct withdrawal; optionally recover exactly the inspected incident.

Run from a root-owned path. Invocation binds the expected boot and exact marker
identity. No permit creation, manual unit starts or coordinator claim clearing.
"""

import argparse
import fcntl
import json
import os
import pathlib
import re
import subprocess
import sys


def require(ok: object) -> None:
    """Refuse the inspection unless every precondition holds."""
    if not ok:
        message = "Native ownership inspection refused"
        raise RuntimeError(message)


def main() -> None:
    """Inspect one unsolicited direct withdrawal at the pinned release."""
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("boot")
    args.add_argument("marker_time", type=float)
    args.add_argument("--return-to-cluster", action="store_true")
    request = args.parse_args()
    release = pathlib.Path("/usr/local/lib/homelab-watchdog-6531d9e8e")
    require(os.uname().nodename == "socrat-4" and os.geteuid() == 0)
    require(pathlib.Path("/usr/local/bin/homelab-watchdog").resolve() == release / "watchdog")
    sys.path.insert(0, str(release / "runtime"))
    import relay

    with (relay.ROOT / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        c = relay.Controller()
        require(c.state.get("return_boot") == request.boot == relay.boot_id())
        require(not pathlib.Path("/run/homelab-direct-native-window").exists())
        condition = subprocess.check_output(
            ["systemctl", "show", relay.AGENT, "--value", "-p", "ExecCondition"],
            text=True,
        )
        require(
            condition.count("argv[]=") == 1
            and "argv[]=/usr/local/bin/homelab-watchdog relay agent-allowed ;" in condition
        )

        def inspect() -> str:
            """Inspect withdrawal preconditions through the pinned controller.

            The failback relies on the pinned controller's durable
            coordinator, capacity gate and rollback.
            """
            c.prerequisites()
            require(
                c.direct_owner() and c.hostport_owner() and c.state["mode"] == "hostport-withdrawal"
            )
            require(
                c.marker.is_file()
                and not c.marker.is_symlink()
                and json.loads(c.marker.read_text())
                == {
                    "at": request.marker_time,
                    "reason": "four data-path failures; local-listener-failed",
                }
                and not c.agent_allowed()
            )
            require(not os.path.lexists(c.direct_permit) and not os.path.lexists(c.permit))
            require(not relay.active(relay.AGENT) and relay.active(relay.NATIVE))
            c.cni_gate("released")
            pid = subprocess.check_output(
                ["systemctl", "show", relay.NATIVE, "--value", "-p", "MainPID"],
                text=True,
            ).strip()
            require(
                pid.isdigit()
                and int(pid) > 1
                and pathlib.Path("/proc", pid, "exe").resolve()
                == pathlib.Path("/usr/local/libexec/xray-transit")
            )
            for proto, ports in [("t", relay.TCP), ("u", relay.UDP)]:
                for port in ports:
                    rows = subprocess.check_output(
                        ["ss", "-Hlnp" + proto, "sport", "=", ":" + str(port)],
                        text=True,
                    ).splitlines()
                    require(len(rows) == 1 and re.findall(r"pid=(\d+)", rows[0]) == [pid])
            require(c.healthy())
            return pid

        pid = inspect()
        subprocess.run(
            ["/usr/local/sbin/homelab-vpn-external-probe"],
            check=True,
            timeout=10,
            stdout=subprocess.DEVNULL,
        )
        require(pid == inspect())
        print(
            "verified: worker fenced; CNI released; eight native sockets; external probe passed",
            flush=True,
        )
        if request.return_to_cluster:
            c.receipt(
                "incident-native-owner-verified",
                pid=int(pid),
                marker_at=request.marker_time,
            )
            c.save(mode="native", failures=0, healthy=True)
            c.failback()
            require(c.state["mode"] == "kubernetes" and not c.marker.exists())
            c.hostport_status()
            print("verified: direct owner restored")


if __name__ == "__main__":
    main()
