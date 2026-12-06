"""One-shot first Pod grant inside a durable coordinated, node-locked migration."""

import os
import subprocess
import time
from pathlib import Path

from direct_sockets import verify_nl_writer_exit
from writer_cluster import container, query
from writer_permit import readmit
from writer_prestart import CRI, KUBECONFIG, LOCK, verify


def pinned_shell(proc, root):
    """Resolve the pinned image's absolute /bin/sh link inside the writer root."""
    shell = root / "bin/sh"
    busybox = root / "bin/busybox"
    return (
        not (root / "bin").is_symlink()
        and shell.is_symlink()
        and os.readlink(shell) == "/bin/busybox"
        and not busybox.is_symlink()
        and busybox.is_file()
        and (proc / "exe").samefile(busybox)
    )


def waiter(uid, *, native_return=False):
    """A Ready projection or free lock cannot identify a live, blocked replacement."""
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
    [pod] = pods["items"]
    ready = False
    if native_return:
        [status] = pod["status"]["containerStatuses"]
        ready = status["ready"]
        if type(ready) is not bool:
            raise RuntimeError("Invalid waiter readiness projection")
    cid = container(pod, uid, ready=ready)
    c = query("crictl", "--config=" + CRI, "inspect", cid)
    s = c["status"]
    pid = int(c["info"]["pid"])
    if not (
        pid > 1
        and s["id"] == cid
        and s["state"] == "CONTAINER_RUNNING"
        and s["labels"]["io.kubernetes.pod.uid"] == uid
        and s["metadata"]["name"] == "primary"
    ):
        raise RuntimeError("No matching waiting writer")
    proc = Path("/proc", str(pid))
    args = (proc / "cmdline").read_bytes().split(b"\0")
    command = pod["spec"]["containers"][0]["command"]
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
        raise RuntimeError("Replacement not held behind writer-only permit")
    return uid, cid, pid, start


def native_fenced():
    """Commission only with native persistently masked, stopped, and no queued job."""
    text = subprocess.check_output(
        [
            "systemctl",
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
        raise RuntimeError("Native writer not persistently fenced")


def grant(session, old, expected_waiter, lock_pin, permit_pin, *, decision_deadline):
    """Caller holds the node mutex; deadline excludes time reserved for recovery."""
    uid = expected_waiter[0]
    if old["uid"] == uid:
        raise RuntimeError("Old and new writer UID coincide")

    def bounded():
        if not time.monotonic() < decision_deadline or session.poll() is not None:
            raise RuntimeError("No decision margin or coordinator")

    def evidence():
        bounded()
        native_fenced()
        verify_nl_writer_exit(old)
        bounded()
        if waiter(uid) != expected_waiter:
            raise RuntimeError("Waiting writer changed")
        verify(old["uid"], *lock_pin)
        native_fenced()
        if waiter(uid) != expected_waiter:
            raise RuntimeError("Waiting writer changed")
        bounded()

    readmit(session, permit_pin, evidence)


class TunnelRejected(RuntimeError):
    """The independent client did not accept the wire; not itself a withdrawal grant."""


def accept(session, name, expected_waiter, lock_pin, *, decision_deadline):
    """Verify the granted Pod in place; no retries, second grant, or implicit COMMIT."""
    from writer_cluster import identity

    def owned():
        if session.poll() is not None or time.monotonic() >= decision_deadline:
            raise RuntimeError("No acceptance margin or coordinator")
        native_fenced()
        receipt = identity(name, expected_waiter[0], lock_pin)
        if receipt[:4] != expected_waiter:
            raise RuntimeError("Accepted process is not the granted waiter")
        return receipt

    before = owned()
    timeout = min(15, decision_deadline - time.monotonic())
    if timeout <= 0:
        raise RuntimeError("No fresh witness margin")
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
        raise TunnelRejected("Independent probe withheld acceptance") from err
    if (
        owned() != before
        or time.monotonic() >= decision_deadline
        or session.poll() is not None
    ):
        raise RuntimeError("New writer changed or decision window expired")
    return before
