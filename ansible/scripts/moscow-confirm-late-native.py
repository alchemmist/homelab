#!/usr/bin/env python3
"""One-shot operator inspection of a fully owned, late-starting native relay.

Does not start or stop units or create permits. Require an open same-boot
operational ticket, exact socket ownership, two live probes and the lock.
Never promote an incomplete withdrawal based solely on a successful probe.
"""

import fcntl
import json
import os
import pathlib
import re
import subprocess
import sys
import time


def require(ok: object) -> None:
    """Refuse the inspection unless one reviewed precondition holds."""
    if not ok:
        msg = "Native ownership inspection refused"
        raise RuntimeError(msg)


def main() -> None:
    """Run the one-shot inspection and record the reviewed native receipt."""
    release = pathlib.Path("/usr/local/lib/homelab-watchdog-6531d9e8e")
    require(os.uname().nodename == "socrat-4" and os.geteuid() == 0)
    require(pathlib.Path("/usr/local/bin/homelab-watchdog").resolve() == release / "watchdog")
    sys.path.insert(0, str(release / "runtime"))
    import relay

    with (relay.ROOT / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        c = relay.Controller()
        ticket = pathlib.Path("/run/homelab-direct-native-window/ticket")
        data = json.loads(ticket.read_text())
        require(data["purpose"] == "return" and data["boot"] == relay.boot_id())
        require(time.monotonic() < data["due"] and not (ticket.parent / "consumed").exists())
        require(relay.active("moscow-verified-cold-return.timer"))
        require(not relay.active("homelab-vpn-transit-watchdog.timer"))

        def inspect() -> str:
            """Re-verify every ownership precondition and return the relay PID."""
            c.prerequisites()
            require(
                c.direct_owner() and c.hostport_owner() and c.state["mode"] == "hostport-withdrawal"
            )
            require(
                c.marker.is_file()
                and not c.marker.is_symlink()
                and c.marker.stat().st_mtime_ns >= data["armed_ns"]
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
        c.receipt("native-inspected-after-late-start", pid=int(pid))
        c.save(mode="native", failures=0, healthy=True)
        print("fully-owned-native-confirmed")


if __name__ == "__main__":
    main()
