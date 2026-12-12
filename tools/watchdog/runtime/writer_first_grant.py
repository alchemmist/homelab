"""One-shot first Pod grant inside a durable coordinated, node-locked migration."""

import os
import subprocess
import time
from pathlib import Path
from typing import cast

from direct_sockets import verify_nl_writer_exit
from writer_cluster import container, query
from writer_permit import readmit
from writer_prestart import CRI, KUBECONFIG, LOCK, verify


def pinned_shell(proc: Path, root: Path) -> bool:
    """Require the pinned image's absolute /bin/sh link inside the writer root."""
    shell = root / "bin/sh"
    busybox = root / "bin/busybox"
    return (
        not (root / "bin").is_symlink()
        and shell.is_symlink()
        and str(shell.readlink()) == "/bin/busybox"
        and not busybox.is_symlink()
        and busybox.is_file()
        and (proc / "exe").samefile(busybox)
    )


def waiter(uid: str, *, native_return: bool = False) -> "tuple[str, str, int, str]":
    """Treat a Ready projection or free lock as never identifying a live, blocked writer."""
    pods = query(
        "kubectl",
        "--kubeconfig=" + KUBECONFIG,
        "--request-timeout=4s",
        "-n",
        "x-ui",
        "get",
        "pods",
        "-l",
        "app.kubernetes.io/name=x-ui",
        "-o",
        "json",
    )
    [pod] = cast("list[dict[str, object]]", pods["items"])
    ready = False
    if native_return:
        [status] = cast(
            "list[dict[str, object]]",
            cast("dict[str, object]", pod["status"])["containerStatuses"],
        )
        if type(status["ready"]) is not bool:
            refusal = "Invalid waiter readiness projection"
            raise RuntimeError(refusal)
        ready = status["ready"]
    cid = container(pod, uid, ready=ready)
    c = query("crictl", "--config=" + CRI, "inspect", cid)
    s = cast("dict[str, object]", c["status"])
    pid = int(cast("str", cast("dict[str, object]", c["info"])["pid"]))
    if not (
        pid > 1
        and s["id"] == cid
        and s["state"] == "CONTAINER_RUNNING"
        and cast("dict[str, object]", s["labels"])["io.kubernetes.pod.uid"] == uid
        and cast("dict[str, object]", s["metadata"])["name"] == "primary"
    ):
        refusal = "No matching waiting writer"
        raise RuntimeError(refusal)
    proc = Path("/proc", str(pid))
    args = (proc / "cmdline").read_bytes().split(b"\0")
    containers = cast(
        "list[dict[str, object]]", cast("dict[str, object]", pod["spec"])["containers"]
    )
    command = [cast("str", x) for x in cast("list[object]", containers[0]["command"])]
    root = proc / "root"
    start = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
    if (
        args != [*(x.encode() for x in command), b""]
        or not pinned_shell(proc, root)
        or not (root / "run/vpn-owner/writer.lock").samefile(LOCK)
        or not (root / "writer-gate").samefile("/usr/local/libexec/vpn-writer-gate")
        or os.path.lexists(root / "run/vpn-owner/writer-cluster")
        or not (root / "run/vpn-owner").samefile("/var/lib/homelab-vpn-owner")
    ):
        refusal = "Replacement not held behind writer-only permit"
        raise RuntimeError(refusal)
    return uid, cid, pid, start


def native_fenced() -> None:
    """Commission only with native persistently masked, stopped, and no queued job."""
    text = subprocess.check_output(
        [
            "/usr/bin/systemctl",
            "show",
            "homelab-vpn-primary.service",
            "-p",
            "LoadState",
            "-p",
            "UnitFileState",
            "-p",
            "MainPID",
            "-p",
            "ActiveState",
            "-p",
            "Job",
        ],
        text=True,
        timeout=3,
    )
    fields = dict(line.split("=", 1) for line in text.splitlines())
    if fields != {
        "LoadState": "masked",
        "UnitFileState": "masked",
        "MainPID": "0",
        "ActiveState": "inactive",
        "Job": "",
    }:
        refusal = "Native writer not persistently fenced"
        raise RuntimeError(refusal)


def grant(
    session: "subprocess.Popen[bytes]",
    old: "dict[str, object]",
    expected_waiter: "tuple[str, str, int, str]",
    lock_pin: "tuple[int, int]",
    permit_pin: "tuple[int, int]",
    *,
    decision_deadline: float,
) -> None:
    """Hold the node mutex while the deadline excludes recovery-reserved time."""
    uid = expected_waiter[0]
    if old["uid"] == uid:
        refusal = "Old and new writer UID coincide"
        raise RuntimeError(refusal)

    def bounded() -> None:
        if not time.monotonic() < decision_deadline or session.poll() is not None:
            refusal = "No decision margin or coordinator"
            raise RuntimeError(refusal)

    def evidence() -> None:
        bounded()
        native_fenced()
        verify_nl_writer_exit(old)
        verify(uid, *lock_pin)
        bounded()
        if waiter(uid) != expected_waiter:
            refusal = "Waiting writer changed"
            raise RuntimeError(refusal)
        native_fenced()
        if waiter(uid) != expected_waiter:
            refusal = "Waiting writer changed"
            raise RuntimeError(refusal)
        bounded()

    readmit(session, permit_pin, evidence)


class TunnelRejectedError(RuntimeError):
    """The independent client did not accept the wire; not itself a withdrawal grant."""


def accept(
    session: "subprocess.Popen[bytes]",
    name: str,
    expected_waiter: "tuple[str, str, int, str]",
    lock_pin: "tuple[int, int]",
    *,
    decision_deadline: float,
) -> "tuple[str, str, int, str, int, int]":
    """Verify the granted Pod in place; no retries, second grant, or implicit COMMIT."""

    def owned() -> "tuple[str, str, int, str, int, int]":
        from writer_cluster import identity

        if session.poll() is not None or time.monotonic() >= decision_deadline:
            refusal = "No acceptance margin or coordinator"
            raise RuntimeError(refusal)
        native_fenced()
        receipt: tuple[str, str, int, str, int, int] = identity(name, expected_waiter[0], lock_pin)
        if receipt[:4] != expected_waiter:
            refusal = "Accepted process is not the granted waiter"
            raise RuntimeError(refusal)
        return receipt

    before = owned()
    timeout = min(15, decision_deadline - time.monotonic())
    if timeout <= 0:
        refusal = "No fresh witness margin"
        raise RuntimeError(refusal)
    try:
        subprocess.run(
            ["/usr/local/sbin/homelab-vpn-fresh-tunnels"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=True,
        )
    except subprocess.CalledProcessError as err:
        if err.returncode != 1:
            raise
        msg = "Independent probe withheld acceptance"
        raise TunnelRejectedError(msg) from err
    if owned() != before or time.monotonic() >= decision_deadline or session.poll() is not None:
        refusal = "New writer changed or decision window expired"
        raise RuntimeError(refusal)
    return before
