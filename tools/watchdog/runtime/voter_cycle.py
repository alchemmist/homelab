"""Candidate live-voter control loop. Not installed as a timer policy by default."""

import json
import os
import re
import secrets
import time
from pathlib import Path

import relay as r


def native_socket_owned(rows, pid, address, port):
    """Require one exact local endpoint and one kernel-reported PID (ss -Hlnpt/u)."""
    if len(rows) != 1:
        return False
    fields = rows[0].split(None, 5)
    return (
        len(fields) == 6
        and fields[3] == f"{address}:{port}"
        and re.findall(r"\bpid=(\d+),", fields[5]) == [str(pid)]
    )


def native_owner(policy, executable, address):
    """Read-only acceptance predicate shared by the entrypoint and its rehearsal."""
    from direct_sockets import parent_owns_barrier

    def identity():
        pid = int(
            r.run(
                ["systemctl", "show", r.NATIVE, "--value", "-p", "MainPID"]
            ).stdout.strip()
        )
        if pid <= 1:
            raise RuntimeError("Invalid native MainPID")
        proc = Path("/proc", str(pid))
        start = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
        if not (proc / "exe").samefile(executable) or not parent_owns_barrier(
            Path("/proc/locks").read_text().splitlines(),
            pid,
            policy["owner_device"],
            policy["owner_inode"],
        ):
            raise RuntimeError("Native executable or lifetime lock mismatch")
        return pid, start

    before = identity()
    for proto, ports in [("t", r.TCP), ("u", r.UDP)]:
        for port in ports:
            rows = r.run(
                ["ss", "-Hlnp" + proto, "sport", "=", ":" + str(port)]
            ).stdout.splitlines()
            if not native_socket_owned(rows, before[0], address, port):
                raise RuntimeError("Native socket mismatch")
    if identity() != before:
        raise RuntimeError("Native process changed during socket census")
    return str(before[0])


def advance(c, barrier, authenticate, native_pid, *, cooldown=1800):
    """Called under the node transaction lock, never by the production worker timer."""
    if not (
        c.direct_owner()
        and c.hostport_owner()
        and c.config.get("observe_direct_exit") is True
    ):
        raise RuntimeError("Not commissioned for direct owner observation")
    mode = c.state["mode"]
    old = c.state.get("serving_identity", {})
    boot = r.boot_id()
    if mode == "kubernetes" and not c.marker.exists():
        c._supervise_cluster(preserve_worker=True)
        old = c.state.get("serving_identity")
        if (
            not old
            or c.state.get("previous_owner_exit") != "confirmed-exited"
            or c.state.get("direct_refusals") != 4
        ):
            return
        with barrier():
            if not c.recovery_scope()["recover_local"]:
                return
            if (
                c._previous_owner_exit() != "confirmed-exited"
                or r.active(r.NATIVE)
                or os.path.lexists(c.permit)
            ):
                return
            c.released()
            c.save(
                mode="voter-closing-admission",
                voter_boot=boot,
                voter_generation=secrets.token_hex(16),
            )
            c.revoke_direct()
            c.save(mode="voter-waiting-for-held-replacement", voter_boot=boot)
        return
    if c.state.get("voter_boot") != boot or not old:
        raise RuntimeError("reboot or missing receipt: inspect")
    if mode == "voter-waiting-for-held-replacement" and not c.marker.exists():
        with barrier():
            if not c.recovery_scope()["recover_local"]:
                return
            c._held_replacement(old["sid"])
            c.released()
            if r.active(r.NATIVE):
                raise RuntimeError("native already active")
            c.save(mode="voter-starting-native", voter_start_pid=os.getpid())
            r.atomic(
                c.marker,
                {
                    "at": time.time(),
                    "boot": boot,
                    "generation": c.state["voter_generation"],
                },
            )
            r.run(["systemctl", "start", r.NATIVE])
            # Type=simple reports started before a launcher has even run. Keep
            # authorization live until actual native ownership has been observed.
            deadline = time.monotonic() + 15
            while True:
                try:
                    native_pid()
                    break
                except (RuntimeError, OSError):
                    if not r.active(r.NATIVE) or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.1)
            c.save(mode="voter-checking-native")
        return
    if not c.marker.is_file() or c.marker.is_symlink():
        raise RuntimeError("lost marker")
    marker = json.loads(c.marker.read_text())
    if (
        marker.get("boot") != boot
        or not c.state.get("voter_generation")
        or marker.get("generation") != c.state["voter_generation"]
        or os.path.lexists(c.permit)
        or os.path.lexists(c.direct_permit)
    ):
        raise RuntimeError("native transaction identity or admission changed")
    if mode == "voter-checking-native":
        pid = native_pid()
        authenticate()
        if native_pid() != pid:
            raise RuntimeError("native changed")
        c.save(mode="native", native_pid=pid, return_after=time.monotonic() + cooldown)
        c.receipt("voter-native-accepted")
        return
    if mode == "native":
        if time.monotonic() < c.state["return_after"]:
            return
        if native_pid() != c.state["native_pid"]:
            raise RuntimeError("native replaced")
        c.save(return_after=time.monotonic() + cooldown)

        def handoff(session):
            def locked():
                if session.poll() is not None:
                    raise RuntimeError("lost coordinator")

            try:
                c._readmit_direct_workload(
                    old["sid"], locked, barrier, authenticate, same_sandbox=True
                )
            except r.PrecommitWitnessUnavailableError:
                locked()
                if (
                    c.state["mode"] != "native"
                    or native_pid() != c.state["native_pid"]
                    or json.loads(c.marker.read_text()) != marker
                    or os.path.lexists(c.permit)
                    or os.path.lexists(c.direct_permit)
                ):
                    raise RuntimeError(
                        "Cannot confirm unchanged precommit owner"
                    ) from None
                c.receipt("return-deferred", reason="voter-native-witness-unavailable")
                # Caller sends ABORT on the existing SSH session and requires RELEASED.

        c._coordinated_return(handoff)
        return
    raise RuntimeError("interrupted handoff: inspect, never replay")
