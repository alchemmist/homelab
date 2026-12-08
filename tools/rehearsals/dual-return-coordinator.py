#!/usr/bin/env python3
"""Disposable protocol-only exercise with actual NL/Moscow clients and forced SSH roles."""

import contextlib
import json
import operator
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import relay
import server

COORD = operator.attrgetter("_coordinated_return")
SSH_PORT = 23222
PID_WAITS = 50
WITNESS_CLAIM = "/var/lib/homelab-vpn-witness/transition.claim"


def require(condition: object, message: str) -> None:
    """Enforce a rehearsal invariant, failing with the given message."""
    if not condition:
        raise RuntimeError(message)


def report(message: object) -> None:
    """Emit one rehearsal observation line to stdout."""
    sys.stdout.write(f"{message}\n")


def cmd(*args: str) -> None:
    """Invoke one rehearsal setup command, requiring a silent zero exit."""
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL)


def require_private_lima() -> None:
    """Fail unless running as disposable Lima root in a private netns."""
    if (
        socket.gethostname() != "lima-ingress-cni-evening"
        or os.geteuid() != 0
        or Path("/proc/self/ns/net").samefile("/proc/1/ns/net")
    ):
        failure = "private Lima namespace required"
        raise RuntimeError(failure)


def stage_witness(
    stack: contextlib.ExitStack,
) -> tuple[Path, relay.Controller, server.Watchdog]:
    """Prepare the relay state, watchdog and cleanup for both clients."""
    d = Path(
        stack.enter_context(tempfile.TemporaryDirectory(prefix="dual-ssh-", dir="/run"))
    )
    for path in (
        Path("/etc/homelab-vpn-failover"),
        Path("/etc/homelab-vpn-transit"),
        Path("/var/lib/homelab-vpn-witness"),
        relay.ROOT.parent,
    ):
        path.mkdir()
        stack.callback(shutil.rmtree, path)
    relay.ROOT.mkdir()
    relay.CONFIG.write_text(json.dumps({"persistent_witness": True}))
    c = relay.Controller()
    c.save(mode="native")
    w = server.Watchdog({"persistent_witness": True})

    cmd("ip", "link", "set", "lo", "up")
    return d, c, w


def write_ssh_files(d: Path) -> Path:
    """Generate the per-role SSH identities, configs and the sshd config."""
    coord = Path(__file__).with_name("coordinator.py").resolve()
    for role in ("host", "socrat-2", "socrat-4"):
        cmd("ssh-keygen", "-q", "-N", "", "-t", "ed25519", "-f", str(d / role))
    (d / "known").write_text(f"[127.0.0.1]:{SSH_PORT} " + (d / "host.pub").read_text())
    for role, base in [("socrat-2", "failover"), ("socrat-4", "transit")]:
        with (d / "authorized").open("a") as f:
            f.write(
                f'restrict,command="/usr/bin/python3 -I {coord} {role}" '
                + (d / (role + ".pub")).read_text()
            )
        Path(f"/etc/homelab-vpn-{base}/transition.ssh").write_text(
            f"Host vpn-transition\n"
            f" HostName 127.0.0.1\n Port {SSH_PORT}\n User root\n"
            f" IdentityFile {d / role}\n IdentitiesOnly yes\n"
            f" UserKnownHostsFile {d}/known\n"
        )
    (d / "sshd").write_text(
        f"ListenAddress 127.0.0.1\n"
        f"Port {SSH_PORT}\n"
        f"HostKey {d}/host\n"
        f"AuthorizedKeysFile {d}/authorized\n"
        "UsePAM no\n"
        "PasswordAuthentication no\n"
        "KbdInteractiveAuthentication no\n"
        "PermitRootLogin forced-commands-only\n"
        "DisableForwarding yes\n"
        f"PidFile {d}/pid\n"
    )
    return Path(WITNESS_CLAIM)


def moscow_scenario(w: server.Watchdog, c: relay.Controller, claim: Path) -> None:
    """Prove the Moscow client defers on the socrat-4 claim, then releases."""

    def moscow_first(session: object) -> None:
        """Defer with the socrat-4 claim intact, then release cleanly."""
        require(
            session is not None and claim.read_text() == "socrat-4\n",
            "Moscow handoff must hold the socrat-4 claim",
        )
        st = claim.stat()
        require(
            w.coordinated_return() == {"mode": "fallback", "return_deferred": True}
            and os.path.samestat(st, claim.stat()),
            "Moscow fallback must defer while pinning the same claim",
        )

    COORD(c)(moscow_first)
    require(not claim.exists(), "claim must be released after Moscow")


def nl_scenario(w: server.Watchdog, c: relay.Controller, claim: Path) -> None:
    """Prove the NL client defers on the socrat-2 claim and releases it."""

    def forbidden(*_args: object) -> dict[str, object]:
        """Reject any competing client that reaches the handoff."""
        failure = "competing client entered handoff"
        raise RuntimeError(failure)

    def nl_first(session: object) -> dict[str, object]:
        """Defer with the socrat-2 claim intact and unchanged metadata."""
        require(
            session is not None and claim.read_text() == "socrat-2\n",
            "NL handoff must hold the socrat-2 claim",
        )
        st = claim.stat()
        COORD(c)(forbidden)
        require(os.path.samestat(st, claim.stat()), "claim must not change")
        return {"mode": "fallback", "return_deferred": True}

    w.warm_return = nl_first
    result = w.coordinated_return()
    require(
        result.get("return_deferred") and not claim.exists(),
        "NL fallback must defer while releasing the claim",
    )


def abort_and_release_scenario(
    w: server.Watchdog, c: relay.Controller, claim: Path
) -> None:
    """Prove the unknown NL outcome aborts while pinning the old claim."""

    def forbidden(*_args: object) -> dict[str, object]:
        """Reject any competing client that reaches the handoff."""
        failure = "competing client entered handoff"
        raise RuntimeError(failure)

    w.warm_return = lambda _lock: {"mode": "unexpected"}
    try:
        w.coordinated_return()
    except RuntimeError as err:
        require(
            "retaining coordinator claim" in str(err),
            "ambiguous outcome must retain the coordinator claim",
        )
    else:
        fail = "ambiguous outcome accepted"
        raise RuntimeError(fail)
    st = claim.stat()
    require(claim.read_text() == "socrat-2\n", "ambiguous claim must remain")
    w.warm_return = forbidden
    COORD(c)(forbidden)
    result = w.coordinated_return()
    require(
        result.get("return_deferred") and os.path.samestat(st, claim.stat()),
        "post-abort deferral must keep the pinned claim stable",
    )


def main() -> None:
    """Drive both SSH roles through the coordinated return protocol."""
    require_private_lima()
    os.umask(0o077)
    with contextlib.ExitStack() as stack:
        d, c, w = stage_witness(stack)
        claim = write_ssh_files(d)
        sshd = subprocess.Popen(["/usr/sbin/sshd", "-D", "-f", str(d / "sshd")])
        stack.callback(sshd.wait, 5)
        stack.callback(sshd.terminate)
        for _ in range(PID_WAITS):
            if (d / "pid").exists():
                break
            time.sleep(0.05)
        moscow_scenario(w, c, claim)
        nl_scenario(w, c, claim)
        abort_and_release_scenario(w, c, claim)
        report(
            "Both actual clients deferred under the other role; acknowledged "
            "aborts released, unknown NL outcome held both participants out"
        )


if __name__ == "__main__":
    main()
