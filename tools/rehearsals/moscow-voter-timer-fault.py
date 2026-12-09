#!/usr/bin/env python3
"""Lab-only injector: delay replacement startup, stop exact container, observe timer.

Mode scope notes. --coordinator-loss simulates an absent HOME site by
rejecting only the disposable loopback coordinator — the durable claim, SSH
policy, controller state and timer are never edited to fake the outage. The
--interrupt-after-condition / --interrupt-lifetime modes rely on the
disposable native unit's ExecStartPre, which signals entry and waits for
release; the orphaned hold they leave behind must not be acquirable or
clearable by a new SSH session. The single-participant section is an
operator-only exercise in this VM, never a production timer action or a way
to take over an SSH session. --restart-voter is a separate restart experiment
that pauses only the lab return scheduler, leaving the native owner, grants,
workload, coordinator and return deadline alone.
"""

import atexit
import json
import os
import pathlib
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from operator import attrgetter
from typing import Protocol, cast

if socket.gethostname() != "lima-ingress-cni-evening" or os.geteuid() != 0:
    failure = "disposable Lima root required"
    raise RuntimeError(failure)
sys.path.insert(0, str(pathlib.Path("/", "tmp", "cri-stage")))
import relay as r

STAGE = pathlib.Path("/", "tmp", "moscow-wireguard-peer.py")


def report(message: object, *, flush: bool = False) -> None:
    """Emit one rehearsal observation line to stdout."""
    sys.stdout.write(f"{message}\n")
    if flush:
        sys.stdout.flush()


def require(condition: object, message: str) -> None:
    """Enforce a rehearsal invariant, failing with the given message."""
    if not condition:
        raise RuntimeError(message)


root = r.ROOT
_live_direct_identity = attrgetter("_live_direct_identity")
_sandbox_owner_attr = attrgetter("_sandbox_owner")
_held_replacement = attrgetter("_held_replacement")
_coordinated_return = attrgetter("_coordinated_return")
_revoke_direct = attrgetter("revoke_direct")


def live_direct_identity(controller: r.Controller) -> dict[str, object]:
    """Return the live container identity recorded by the relay controller."""
    return cast("dict[str, object]", _live_direct_identity(controller))


class ReconcileSession(Protocol):
    """Pollable session used by the operator reconciliation hand-off."""

    def poll(self) -> int | None:
        """Return the session pid after exit, or None while it still lives."""
        ...


def tunnels() -> None:
    """Re-run the loopback WireGuard witness peer inside the voter namespace."""
    run(
        "ip",
        "netns",
        "exec",
        "voter-udp",
        "python3",
        "-I",
        str(STAGE),
    )


def release() -> str:
    """Drop the injected loopback coordinator-loss rule."""
    return run("iptables", "-D", "OUTPUT", *fixture_rule)


k = [
    "k3s",
    "kubectl",
    "--kubeconfig=/var/tmp/real-writer.snNve0nj/k",
    "--request-timeout=8s",
]
w = [*k, "-n", "traefik-moscow"]
d = "deploy/moscow-direct-owner"


def run(*args: str) -> str:
    """Run one rehearsal command, returning stripped stdout."""
    return subprocess.check_output(args, text=True, timeout=100).strip()


def status() -> dict[str, object]:
    """Read the relay controller state snapshot."""
    return cast("dict[str, object]", json.loads((root / "state.json").read_text()))


def wait(f: Callable[[dict[str, object]], object], deadline: float = 95) -> dict[str, object]:
    """Poll state until the predicate holds or the deadline elapses."""
    until = time.monotonic() + deadline
    while True:
        s = status()
        if f(s):
            return s
        if time.monotonic() > until:
            raise RuntimeError(
                "deadline: "
                + str(
                    {
                        key: s.get(key)
                        for key in (
                            "mode",
                            "failure_scope",
                            "previous_owner_exit",
                            "direct_refusals",
                            "activation_hold",
                        )
                    }
                )
            )
        time.sleep(0.15)


run("systemctl", "stop", "exit-watch.timer", "exit-watch.service")
pid = run("systemctl", "show", "relay-voter-lab", "--value", "-p", "MainPID")
patch = [
    {
        "op": "replace",
        "path": "/spec/template/spec/containers/0/command",
        "value": ["/bin/sh", "-ec", 'sleep 24; exec /run/vpn-direct-gate "$@"', "--"],
    }
]
run(*w, "patch", d, "--type=json", "-p", json.dumps(patch))
run(*w, "rollout", "status", d, "--timeout=90s")
cid = str(live_direct_identity(r.Controller())["cid"])
run("systemctl", "start", "exit-watch.timer")


def lease_ready(state: dict[str, object]) -> bool:
    """Check the healthy lease carries the exact replacement container id."""
    return (
        bool(state.get("healthy"))
        and str(cast("dict[str, object]", state.get("serving_identity")).get("cid")) == cid
    )


s = wait(lease_ready)
require(
    not list(root.glob("*voter-native-accepted.json")),
    '[1] not list(root.glob("*voter-native-accepted.json"))',
)
fixture_rule: list[str] = []
coordinator_loss = sys.argv[1:] == ["--coordinator-loss"]
if coordinator_loss:
    require(
        r.Controller().config.get("fixture_udp_witness") is True,
        "fixture UDP witness must stay on for the coordinator-loss drill",
    )
    fixture_rule = [
        "-o",
        "lo",
        "-d",
        "127.0.0.1/32",
        "-p",
        "tcp",
        "--dport",
        "23222",
        "-m",
        "comment",
        "--comment",
        "fixture-coordinator-loss",
        "-j",
        "REJECT",
        "--reject-with",
        "tcp-reset",
    ]
    run("iptables", "-I", "OUTPUT", "1", *fixture_rule)
    atexit.register(release)
    tunnels()
    require(
        status()["mode"] == "kubernetes",
        '[1] status()["mode"] == "kubernetes"',
    )
    require(
        live_direct_identity(r.Controller())["cid"] == cid,
        "live direct container identity must stay put during loss drill",
    )
t0 = time.monotonic()
run("k3s", "crictl", "stop", cid)
if sys.argv[1:] in (["--interrupt-after-condition"], ["--interrupt-lifetime"]):
    lab = pathlib.Path("/run/relay-timer-test")
    s = wait(
        lambda state: state.get("mode") == "voter-starting-native" and (lab / "prestart").exists()
    )
    starter = int(run("systemctl", "show", "exit-watch.service", "--value", "-p", "MainPID"))
    require(
        starter > 1,
        "[1] starter > 1",
    )
    require(
        starter == s["voter_start_pid"],
        '[2] starter == s["voter_start_pid"]',
    )
    require(
        not r.active(r.NATIVE),
        "[1] not r.active(r.NATIVE)",
    )
    require(
        r.Controller().marker.is_file(),
        "[2] r.Controller().marker.is_file()",
    )
    run("systemctl", "stop", "exit-watch.timer")
    run(
        "systemctl",
        "kill",
        "--signal=SIGKILL",
        "--kill-whom=main",
        "exit-watch.service",
    )
    wait(lambda _: not pathlib.Path(f"/proc/{starter}").exists())
    (lab / "continue").touch()
    if sys.argv[1:] == ["--interrupt-lifetime"]:
        wait(lambda _: run("systemctl", "show", r.NATIVE, "--value", "-p", "Result") == "exit-code")
        require(
            not r.active(r.NATIVE),
            "[1] not r.active(r.NATIVE)",
        )
        require(
            status()["mode"] == "voter-starting-native",
            '[2] status()["mode"] == "voter-starting-native"',
        )
        require(
            not os.path.lexists(r.Controller().direct_permit),
            "[24] not os.path.lexists(r.Controller().direct_permit)",
        )
        r.Controller().released()
        run(*k, "create", "cm", "interrupted-api-write", "--from-literal=value=held")
        require(
            run("systemctl", "show", "relay-voter-lab", "--value", "-p", "MainPID") == pid,
            "voter process id must survive the native exec veto",
        )
        report(
            "Native exec vetoed after starter exit; no serving ports, "
            "no grant, voter accepted write"
        )
        sys.exit(0)
    wait(lambda _: r.active(r.NATIVE))
    native = run("systemctl", "show", r.NATIVE, "--value", "-p", "MainPID")
    require(
        pathlib.Path(f"/proc/{native}/exe").samefile("/run/cri-xray/app/bin/xray-linux-arm64"),
        "native worker must still be the xray gate binary",
    )
    wait(
        lambda _: any(
            f"pid={native}," in row and "91.189.82.238:443" in row
            for row in run("ss", "-Hlnpt", "sport", "=", ":443").splitlines()
        )
    )
    require(
        status()["mode"] == "voter-starting-native",
        '[1] status()["mode"] == "voter-starting-native"',
    )
    require(
        not os.path.lexists(r.Controller().direct_permit),
        "[2] not os.path.lexists(         r.Controller().direct_permit     )",
    )
    run(*k, "create", "cm", "interrupted-api-write", "--from-literal=value=held")
    require(
        run("systemctl", "show", "relay-voter-lab", "--value", "-p", "MainPID") == pid,
        '[11] run("systemctl", "show", "relay-voter-lab", "--value", "-p", "MainPID") == pid',
    )
    report(
        "Unsafe commissioning boundary confirmed: native bound TCP/443 "
        "after starter exit; grant remained revoked and voter accepted write"
    )
    sys.exit(0)
s = wait(lambda s: s.get("mode") == "native")
tn = time.monotonic()
run(*k, "create", "cm", "timer-native-write", "--from-literal=value=native-active")
recover_stopped = sys.argv[1:] == ["--reconcile-stopped-claim"]
post_stop = sys.argv[1:] == ["--interrupt-stopped-claim"] or recover_stopped
if sys.argv[1:] == ["--interrupt-held-claim"] or post_stop:
    lab = pathlib.Path("/run/relay-timer-test")
    (lab / ("interrupt-stopped" if post_stop else "interrupt-held")).touch(exist_ok=False)
    native = str(s["native_pid"])
    c = r.Controller()
    marker = c.marker.read_bytes()
    claim = pathlib.Path("/var/lib/homelab-vpn-witness/transition.claim")
    wait(lambda _: (lab / "held-ready").exists())
    require(
        claim.read_bytes() == b"socrat-4\n",
        '[12] claim.read_bytes() == b"socrat-4\\n"',
    )
    st = claim.stat()
    starter = int(run("systemctl", "show", "exit-watch.service", "--value", "-p", "MainPID"))
    require(
        starter > 1,
        "[13] starter > 1",
    )
    children = pathlib.Path(f"/proc/{starter}/task/{starter}/children").read_text().split()
    [session] = [
        int(p) for p in children if pathlib.Path(f"/proc/{p}/exe").samefile("/usr/bin/ssh")
    ]
    os.kill(session, 9)
    wait(
        lambda _: pathlib.Path(f"/proc/{session}/stat").read_text().split(") ")[1].startswith("Z ")
    )
    (lab / "held-release").touch()
    wait(lambda state: state.get("mode") == "voter-return-needs-inspection")
    refused = subprocess.run(
        [
            "ssh",
            "-T",
            "-F",
            "/etc/homelab-vpn-transit/transition.ssh",
            "-oBatchMode=yes",
            "-oStrictHostKeyChecking=yes",
            "vpn-transition",
        ],
        input=b"",
        capture_output=True,
        timeout=8,
        check=False,
    )
    require(
        refused.returncode == 1,
        "[1] refused.returncode == 1",
    )
    require(
        not refused.stdout,
        "[2] not refused.stdout",
    )
    require(
        os.path.samestat(st, claim.stat()),
        "[3] os.path.samestat(st, claim.stat())",
    )
    require(
        claim.read_bytes() == b"socrat-4\n",
        '[4] claim.read_bytes() == b"socrat-4\\n"',
    )
    require(
        c.marker.read_bytes() == marker,
        "[1] c.marker.read_bytes() == marker",
    )
    require(
        not os.path.lexists(c.direct_permit),
        "[2] not os.path.lexists(c.direct_permit)",
    )
    if post_stop:
        import errno

        def closed() -> None:
            """Recheck the stopped-native closure invariants."""
            require(
                status()["mode"] == "voter-return-needs-inspection",
                '[1] status()["mode"] == "voter-return-needs-inspection"',
            )
            require(
                status()["interrupted_phase"] == "voter-stopping-native",
                '[2] status()["interrupted_phase"] == "voter-stopping-native"',
            )
            require(
                status()["healthy"] is False,
                '[3] status()["healthy"] is False',
            )
            require(
                not r.active(r.NATIVE),
                "[1] not r.active(r.NATIVE)",
            )
            require(
                not pathlib.Path(f"/proc/{native}").exists(),
                '[2] not pathlib.Path(f"/proc/{native}").exists()',
            )
            require(
                not os.path.lexists(c.permit),
                "[1] not os.path.lexists(c.permit)",
            )
            require(
                not os.path.lexists(c.direct_permit),
                "[2] not os.path.lexists(                 c.direct_permit             )",
            )
            c.released()
            with socket.socket() as sock:
                sock.settimeout(2)
                require(
                    sock.connect_ex(("91.189.82.238", 443)) == errno.ECONNREFUSED,
                    '[39] sock.connect_ex(("91.189.82.238", 443)) == errno.ECONNREFUSED',
                )

        closed()

        def invocation() -> str:
            """Return the monotonic start timestamp of the last timer run.

            Observation only: the subsequent timer invocation is watched
            without granting or repairing anything.
            """
            return run(
                "systemctl",
                "show",
                "exit-watch.service",
                "--value",
                "-p",
                "ExecMainStartTimestampMonotonic",
            )

        previous = invocation()
        wait(lambda _: int(invocation()) > int(previous))
        closed()
        require(
            os.path.samestat(st, claim.stat()),
            "[1] os.path.samestat(st, claim.stat())",
        )
        require(
            claim.read_bytes() == b"socrat-4\n",
            '[2] claim.read_bytes() == b"socrat-4\\n"',
        )
        run(
            *k,
            "create",
            "cm",
            "interrupted-return-api-write",
            "--from-literal=value=held",
        )
    else:
        require(
            run("systemctl", "show", r.NATIVE, "--value", "-p", "MainPID") == native,
            '[27] run("systemctl", "show", r.NATIVE, "--value", "-p", "MainPID") == native',
        )
        run(
            "ip",
            "netns",
            "exec",
            "voter-udp",
            "python3",
            "-I",
            str(STAGE),
        )
    require(
        not list(root.glob("*voter-direct-return-accepted.json")),
        '[16] not list(root.glob("*voter-direct-return-accepted.json"))',
    )
    require(
        run("systemctl", "show", "relay-voter-lab", "--value", "-p", "MainPID") == pid,
        '[17] run("systemctl", "show", "relay-voter-lab", "--value", "-p", "MainPID") == pid',
    )
    report(
        "Lost claim after native stop: ports released, TCP refused, grants "
        "closed across another tick, durable claim retained and API writable"
        if post_stop
        else "Lost acknowledged SSH claim after waiter proof: same native "
        "owner serving both tunnels; durable claim unchanged, second session "
        "denied, inspection required"
    )
    if recover_stopped:
        import fcntl
        import hmac
        import secrets

        from voter_admission import exclusive

        run("systemctl", "stop", "exit-watch.timer", "exit-watch.service")
        c = r.Controller()
        old = str(cast("dict[str, object]", c.state["serving_identity"])["sid"])
        pin = cast("dict[str, object]", c.config["direct_voter_gate"])

        def barrier() -> AbstractContextManager[None]:
            """Hold the exclusive operator admission lock for the hand-off."""

            def acquire() -> AbstractContextManager[None]:
                return exclusive(
                    c.permit.with_name("admission.lock"),
                    (pin["device"], pin["inode"]),
                )

            return acquire()

        def prove_closed() -> object:
            """Recheck invariants, then return the held replacement identity."""
            closed()
            require(
                marker == c.marker.read_bytes(),
                "[1] marker == c.marker.read_bytes()",
            )
            require(
                json.loads(marker)["generation"] == c.state["voter_generation"],
                '[2] json.loads(marker)["generation"] == c.state["voter_generation"]',
            )
            require(
                c.state["voter_boot"] == r.boot_id(),
                '[3] c.state["voter_boot"] == r.boot_id()',
            )
            c.cni_gate("released")
            return _held_replacement(c)(old)

        with (root / "lock").open("a") as local:
            fcntl.flock(local, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with barrier(), (claim.parent / "transition.lock").open("r") as mutex:
                fcntl.flock(mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
                expected = prove_closed()
                require(
                    os.path.samestat(st, claim.lstat()),
                    "[1] os.path.samestat(st, claim.lstat())",
                )
                require(
                    claim.read_bytes() == b"socrat-4\n",
                    '[2] claim.read_bytes() == b"socrat-4\\n"',
                )
                require(
                    st.st_nlink == 1,
                    "[3] st.st_nlink == 1",
                )
                archived = claim.with_name(f"interrupted-{st.st_ino}.claim")
                require(
                    not os.path.lexists(archived),
                    "[41] not os.path.lexists(archived)",
                )
                claim.rename(archived)
                fd = os.open(claim.parent, os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)

            def handoff(session: ReconcileSession) -> None:
                """Drive the coordinated return against one session lock."""

                def locked() -> None:
                    """Abort when the observed session no longer exists."""
                    if session.poll() is not None:
                        failure = "fresh session lost"
                        raise RuntimeError(failure)

                with barrier():
                    require(
                        prove_closed() == expected,
                        "[1] prove_closed() == expected",
                    )
                    require(
                        claim.stat().st_ino != st.st_ino,
                        "[2] claim.stat().st_ino != st.st_ino",
                    )
                    require(
                        claim.read_bytes() == b"socrat-4\n",
                        '[3] claim.read_bytes() == b"socrat-4\\n"',
                    )
                    locked()
                    c.save(mode="fixture-reconciling-direct", healthy=False)
                    r.atomic(
                        c.direct_permit,
                        {"owner": "traefik-direct", "boot": r.boot_id()},
                    )
                try:
                    deadline = time.monotonic() + 30
                    actual: dict[str, object] = {}
                    while True:
                        locked()
                        try:
                            actual = live_direct_identity(c)
                            break
                        except RuntimeError:
                            if time.monotonic() >= deadline:
                                raise
                            time.sleep(0.2)
                    require(
                        actual == expected,
                        "[1] actual == expected",
                    )
                    require(
                        _sandbox_owner_attr(c)() == old,
                        "claim owner must remain the archived replacement owner",
                    )
                    require(
                        not r.active(r.NATIVE),
                        "[3] not r.active(r.NATIVE)",
                    )
                    nonce = secrets.token_bytes(32)
                    with (
                        socket.create_connection(("91.189.82.238", 32083), 3) as sock,
                        sock.makefile("rb") as stream,
                    ):
                        sock.sendall(nonce)
                        require(
                            hmac.compare_digest(
                                stream.read(32),
                                hmac.digest((lab / "secret").read_bytes(), nonce, "sha256"),
                            ),
                            "secret echo must authenticate against the lab key",
                        )
                    run(
                        "ip",
                        "netns",
                        "exec",
                        "voter-udp",
                        "python3",
                        "-I",
                        str(STAGE),
                    )
                    require(
                        live_direct_identity(c) == expected,
                        "live identity must stay identical across the proof",
                    )
                    require(
                        not r.active(r.NATIVE),
                        "[2] not r.active(r.NATIVE)",
                    )
                    require(
                        c.marker.read_bytes() == marker,
                        "[3] c.marker.read_bytes() == marker",
                    )
                    locked()
                    c.marker.unlink()
                    c.save(mode="kubernetes", healthy=True, failures=0, direct_refusals=0)
                except Exception:
                    _revoke_direct(c)()
                    c.save(mode="fixture-reconcile-needs-inspection", healthy=False)
                    raise

            _coordinated_return(c)(handoff)
            require(
                c.state["mode"] == "kubernetes",
                '[1] c.state["mode"] == "kubernetes"',
            )
            require(
                not os.path.lexists(claim),
                "[2] not os.path.lexists(claim)",
            )
            require(
                archived.stat().st_ino == st.st_ino,
                "[3] archived.stat().st_ino == st.st_ino",
            )
            require(
                archived.read_bytes() == b"socrat-4\n",
                '[4] archived.read_bytes() == b"socrat-4\\n"',
            )
            c.receipt(
                "fixture-operator-direct-reconciled",
                archived_inode=st.st_ino,
                replacement=expected,
            )
        run("systemctl", "start", "exit-watch.timer")
        require(
            run("systemctl", "show", "relay-voter-lab", "--value", "-p", "MainPID") == pid,
            "voter process id must stay stable during native self return",
        )
        report(
            "Operator recovery: exact orphan archived, distinct SSH claim "
            "committed and released after same-container lock/socket and "
            "fresh TCP/WG/AWG proofs"
        )
    sys.exit(0)
if coordinator_loss:
    native = str(s["native_pid"])
    c = r.Controller()
    marker = c.marker.read_bytes()
    claim = pathlib.Path("/var/lib/homelab-vpn-witness/transition.claim")

    def deferred() -> set[str]:
        """Collect receipts of return deferrals caused by the witness lock."""
        return {
            p.name
            for p in root.glob("*-return-deferred.json")
            if json.loads(p.read_bytes()).get("reason") == "witness-lock-not-granted"
        }

    seen = deferred()

    def grew(state: dict[str, object], _seen: set[str] = seen) -> bool:
        """Check that native stays up and a fresh deferral receipt appeared."""
        return state.get("mode") == "native" and bool(deferred() - _seen)

    for _ in range(2):
        wait(grew)
        seen = deferred()
        seen = deferred()
        tunnels()
        require(
            run("systemctl", "show", r.NATIVE, "-p", "MainPID", "--value") == native,
            '[1] run("systemctl", "show", r.NATIVE, "-p", "MainPID", "--value") == native',
        )
        require(
            c.marker.read_bytes() == marker,
            "[2] c.marker.read_bytes() == marker",
        )
        require(
            not os.path.lexists(c.direct_permit),
            "[3] not os.path.lexists(c.direct_permit)",
        )
        require(
            not os.path.lexists(claim),
            "[4] not os.path.lexists(claim)",
        )
    release()
    atexit.unregister(release)
    report(
        "Coordinator unreachable: direct survived; two automatic return "
        "deferrals kept native serving fresh WG/AWG with closed grant and "
        "no claim",
        flush=True,
    )
if sys.argv[1:] == ["--restart-voter"]:
    run("systemctl", "stop", "exit-watch.timer", "exit-watch.service")
    from direct_sockets import parent_owns_barrier

    c = r.Controller()
    pin = cast("dict[str, object]", c.config["direct_voter_gate"])
    native = str(status()["native_pid"])
    marker = c.marker.read_bytes()
    require(
        c.config.get("fixture_udp_witness") is True,
        '[18] c.config.get("fixture_udp_witness") is True',
    )
    require(
        run("systemctl", "show", "relay-voter-lab", "-p", "KillMode", "--value") == "process",
        "voter unit must keep KillMode=process",
    )

    def verify_native() -> None:
        """Recheck every native-serving invariant after a voter restart."""
        require(
            status()["mode"] == "native",
            '[1] status()["mode"] == "native"',
        )
        require(
            c.marker.read_bytes() == marker,
            "[2] c.marker.read_bytes() == marker",
        )
        require(
            not os.path.lexists(c.direct_permit),
            "[3] not os.path.lexists(c.direct_permit)",
        )
        require(
            run("systemctl", "show", r.NATIVE, "-p", "MainPID", "--value") == native,
            '[31] run("systemctl", "show", r.NATIVE, "-p", "MainPID", "--value") == native',
        )
        require(
            pathlib.Path(f"/proc/{native}/exe").samefile("/run/cri-xray/app/bin/xray-linux-arm64"),
            "native worker binary must stay identical across the drill",
        )
        require(
            parent_owns_barrier(
                pathlib.Path("/proc/locks").read_text().splitlines(),
                int(native),
                pin["owner_device"],
                pin["owner_inode"],
            ),
            "native worker must still own the barrier flock",
        )
        for proto, ports in [("t", r.TCP), ("u", r.UDP)]:
            for port in ports:
                rows = run("ss", "-Hlnp" + proto, "sport", "=", ":" + str(port)).splitlines()
                require(
                    len(rows) == 1,
                    "[1] len(rows) == 1",
                )
                require(
                    f"pid={native}," in rows[0],
                    '[2] f"pid={native}," in rows[0]',
                )
                require(
                    f"91.189.82.238:{port}" in rows[0],
                    '[3] f"91.189.82.238:{port}" in rows[0]',
                )
        run(
            "ip",
            "netns",
            "exec",
            "voter-udp",
            "python3",
            "-I",
            str(STAGE),
        )

    uid = run(*k, "get", "cm", "timer-native-write", "-o", "jsonpath={.metadata.uid}")
    verify_native()
    run("systemctl", "stop", "relay-voter-lab")
    require(
        not pathlib.Path(f"/proc/{pid}").exists(),
        '[20] not pathlib.Path(f"/proc/{pid}").exists()',
    )
    verify_native()
    run("systemctl", "start", "relay-voter-lab")
    newpid = run("systemctl", "show", "relay-voter-lab", "-p", "MainPID", "--value")
    require(
        int(newpid) > 1,
        "[1] int(newpid) > 1",
    )
    require(
        newpid != pid,
        "[2] newpid != pid",
    )
    wait(
        lambda _: (
            subprocess.run(
                [
                    "k3s",
                    "kubectl",
                    "--kubeconfig=/var/tmp/real-writer.snNve0nj/k",
                    "--request-timeout=8s",
                    "get",
                    "--raw=/readyz",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            ).returncode
            == 0
        )
    )
    verify_native()
    require(
        run(*k, "get", "cm", "timer-native-write", "-o", "jsonpath={.metadata.uid}") == uid,
        "timer receipt configmap must keep its uid",
    )
    run(
        *k,
        "create",
        "cm",
        "voter-restarted-under-native",
        "--from-literal=value=verified",
    )
    report(
        "Xray PID, full public sockets and lifetime flock stable; new WG "
        "and AWG peers passed before, during and after voter stop; API write "
        "accepted",
        flush=True,
    )
    pid = newpid
    run("systemctl", "start", "exit-watch.timer")
s = wait(
    lambda s: (
        s.get("mode") == "kubernetes" and list(root.glob("*voter-direct-return-accepted.json"))
    )
)
tf = time.monotonic()
require(
    not r.Controller().marker.exists(),
    "[1] not r.Controller().marker.exists()",
)
require(
    not pathlib.Path("/var/lib/homelab-vpn-witness/transition.claim").exists(),
    '[2] not pathlib.Path("/var/lib/homelab-vpn-witness/transition.claim").exists()',
)
require(
    run("systemctl", "show", "relay-voter-lab", "--value", "-p", "MainPID") == pid,
    '[1] run("systemctl", "show", "relay-voter-lab", "--value", "-p", "MainPID") == pid',
)
require(
    run(*k, "get", "cm", "timer-native-write", "-o", "jsonpath={.data.value}") == "native-active",
    '[2] run(*k, "get", "cm", "timer-native-write", "-o", "jsonpath={.data.value}")     == "na...',
)
new = live_direct_identity(r.Controller())
require(
    new["cid"] != cid,
    '[1] new["cid"] != cid',
)
require(
    new["sid"] == cast("dict[str, object]", s["serving_identity"])["sid"],
    "return must preserve the serving sandbox identity",
)
report(
    f"observed round trip: native +{tn - t0:.1f}s, direct +{tf - t0:.1f}s; "
    "API write, new container same sandbox, expected voter PID verified, "
    "no claim or marker"
)
