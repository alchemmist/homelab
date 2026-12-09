#!/usr/bin/env python3
"""Candidate live-voter control loop. Not installed as a timer policy by default."""

import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

import relay as r
from direct_sockets import parent_owns_barrier

if TYPE_CHECKING:
    import subprocess
    from collections.abc import Callable
    from contextlib import AbstractContextManager

SS_ROW_FIELD_COUNT = 6
DIRECT_REFUSAL_COUNT = 4


def native_socket_owned(rows: "list[str]", pid: int, address: str, port: int) -> bool:
    """Require one exact local endpoint and one kernel-reported PID (ss -Hlnpt/u)."""
    if len(rows) != 1:
        return False
    fields = rows[0].split(None, 5)
    return (
        len(fields) == SS_ROW_FIELD_COUNT
        and fields[3] == f"{address}:{port}"
        and re.findall(r"\bpid=(\d+),", fields[5]) == [str(pid)]
    )


def native_owner(policy: "dict[str, object]", executable: str, address: str) -> str:
    """Read-only acceptance predicate shared by the entrypoint and its rehearsal."""

    def identity() -> "tuple[int, str]":
        pid = int(r.run(["systemctl", "show", r.NATIVE, "--value", "-p", "MainPID"]).stdout.strip())
        if pid <= 1:
            msg = "Invalid native MainPID"
            raise RuntimeError(msg)
        proc = Path("/proc", str(pid))
        start = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
        if not (proc / "exe").samefile(executable) or not parent_owns_barrier(
            Path("/proc/locks").read_text().splitlines(),
            pid,
            cast("int", policy["owner_device"]),
            cast("int", policy["owner_inode"]),
        ):
            msg = "Native executable or lifetime lock mismatch"
            raise RuntimeError(msg)
        return pid, start

    before = identity()
    for proto, ports in [("t", r.TCP), ("u", r.UDP)]:
        for port in ports:
            rows = r.run(["ss", "-Hlnp" + proto, "sport", "=", ":" + str(port)]).stdout.splitlines()
            if not native_socket_owned(rows, before[0], address, port):
                msg = "Native socket mismatch"
                raise RuntimeError(msg)
    if identity() != before:
        msg = "Native process changed during socket census"
        raise RuntimeError(msg)
    return str(before[0])


def _close_admission(
    c: "r.Controller", barrier: "Callable[[], AbstractContextManager[None]]", boot: str
) -> None:
    """Require the exit receipt, then recheck exclusivity under the recovery barrier."""
    c._supervise_cluster(preserve_worker=True)
    old = cast("dict[str, object]", c.state.get("serving_identity"))
    if (
        not old
        or c.state.get("previous_owner_exit") != "confirmed-exited"
        or c.state.get("direct_refusals") != DIRECT_REFUSAL_COUNT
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


def _start_held_replacement(
    c: "r.Controller",
    barrier: "Callable[[], AbstractContextManager[None]]",
    native_pid: "Callable[[], str]",
    old: "dict[str, object]",
    boot: str,
) -> None:
    """Keep the held-owner proof and native startup confirmation inside one barrier."""
    with barrier():
        if not c.recovery_scope()["recover_local"]:
            return
        c._held_replacement(cast("str", old["sid"]))
        c.released()
        if r.active(r.NATIVE):
            msg = "native already active"
            raise RuntimeError(msg)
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


def _transaction_marker(c: "r.Controller", boot: str) -> "dict[str, object]":
    """Reject a stale generation, lost marker or reopened admission before handoff."""
    if not c.marker.is_file() or c.marker.is_symlink():
        msg = "lost marker"
        raise RuntimeError(msg)
    marker = json.loads(c.marker.read_text())
    if (
        marker.get("boot") != boot
        or not c.state.get("voter_generation")
        or marker.get("generation") != c.state["voter_generation"]
        or os.path.lexists(c.permit)
        or os.path.lexists(c.direct_permit)
    ):
        msg = "native transaction identity or admission changed"
        raise RuntimeError(msg)
    return cast("dict[str, object]", marker)


def _coordinated_return(
    c: "r.Controller",
    marker: "dict[str, object]",
    readmit: "Callable[[Callable[[], None]], None]",
    native_pid: "Callable[[], str]",
) -> None:
    """Keep the coordinator session and its precommit witness checks in a single transaction."""

    def handoff(session: "subprocess.Popen[bytes]") -> None:
        """Re-admit the direct workload, deferring return when the witness is unavailable.

        The caller sends ABORT on the existing SSH session and
        requires RELEASED.
        """

        def locked() -> None:
            if session.poll() is not None:
                msg = "lost coordinator"
                raise RuntimeError(msg)

        try:
            readmit(locked)
        except r.PrecommitWitnessUnavailableError:
            locked()
            if (
                c.state["mode"] != "native"
                or native_pid() != c.state["native_pid"]
                or json.loads(c.marker.read_text()) != marker
                or os.path.lexists(c.permit)
                or os.path.lexists(c.direct_permit)
            ):
                msg = "Cannot confirm unchanged precommit owner"
                raise RuntimeError(msg) from None
            c.receipt("return-deferred", reason="voter-native-witness-unavailable")

    c._coordinated_return(handoff)


def _authenticated_owner(
    native_pid: "Callable[[], str]", authenticate: "Callable[[], None]"
) -> str:
    """Accept the authenticated probe only if the serving process remained unchanged."""
    pid = native_pid()
    authenticate()
    if native_pid() != pid:
        msg = "native changed"
        raise RuntimeError(msg)
    return pid


def advance(
    c: "r.Controller",
    barrier: "Callable[[], AbstractContextManager[None]]",
    authenticate: "Callable[[], None]",
    native_pid: "Callable[[], str]",
    *,
    cooldown: int = 1800,
) -> None:
    """Advance the voter transaction under the node transaction lock.

    Never called by the production worker timer. Type=simple reports
    started before a launcher has even run, so authorization is kept
    live until actual native ownership has been observed.
    """
    if not (
        c.direct_owner() and c.hostport_owner() and c.config.get("observe_direct_exit") is True
    ):
        msg = "Not commissioned for direct owner observation"
        raise RuntimeError(msg)
    mode = c.state["mode"]
    old = cast("dict[str, object]", c.state.get("serving_identity", {}))
    boot = r.boot_id()
    if mode == "kubernetes" and not c.marker.exists():
        _close_admission(c, barrier, boot)
        return
    if c.state.get("voter_boot") != boot or not old:
        msg = "reboot or missing receipt: inspect"
        raise RuntimeError(msg)
    if mode == "voter-waiting-for-held-replacement" and not c.marker.exists():
        _start_held_replacement(c, barrier, native_pid, old, boot)
        return
    marker = _transaction_marker(c, boot)
    if mode == "voter-checking-native":
        pid = _authenticated_owner(native_pid, authenticate)
        c.save(mode="native", native_pid=pid, return_after=time.monotonic() + cooldown)
        c.receipt("voter-native-accepted")
        return
    if mode == "native":
        if time.monotonic() < cast("float", c.state["return_after"]):
            return
        if native_pid() != c.state["native_pid"]:
            msg = "native replaced"
            raise RuntimeError(msg)
        c.save(return_after=time.monotonic() + cooldown)

        def readmit(locked: "Callable[[], None]") -> None:
            c._readmit_direct_workload(
                cast("str", old["sid"]), locked, barrier, authenticate, same_sandbox=True
            )

        _coordinated_return(c, marker, readmit, native_pid)
        return
    msg = "interrupted handoff: inspect, never replay"
    raise RuntimeError(msg)
