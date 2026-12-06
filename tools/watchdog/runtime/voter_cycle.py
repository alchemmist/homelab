"""Candidate live-voter control loop. Not installed as a timer policy by default."""

import json
import os
import secrets
import time

import relay as r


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
