#!/usr/bin/env python3
"""Synthetic writer handback only: real SSH protocol, no production VPN credentials."""

import hashlib
import json
import os
import runpy
import shutil
import socket
import subprocess as sp
import sys
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    import server

Candidate = tuple[str, str, int, str]
CONTAINER_ID_HEX_LENGTH = 64
HANDBACK_TIMEOUT_SECONDS = 55
WIRE_WARMUP_REPLIES = 3
WIRE_SAMPLE_FIELD_COUNT = 3
LOCKS_FIELD_COUNT = 8
WIRE_MONITOR_STOP_SECONDS = 6
WIRE_RETURN_TIMEOUT_SECONDS = 45


def bind_candidate(expected_uid: str, previous: Candidate | None, identity: Candidate) -> Candidate:
    """Once a running CRI candidate is observed, only its exec is admissible."""
    uid, cid, pid, start = identity
    if (
        uid != expected_uid
        or len(cid) != CONTAINER_ID_HEX_LENGTH
        or any(c not in "0123456789abcdef" for c in cid)
        or pid <= 1
        or not start.isdecimal()
        or int(start) <= 0
        or previous not in (None, identity)
    ):
        message = "Unexpected or replaced handback candidate"
        raise RuntimeError(message)
    return identity


def _read(*cmd: str) -> str:
    return sp.check_output(cmd, text=True, timeout=5).strip()


def _cmd(*args: str) -> None:
    sp.run(args, check=True, timeout=10, stdout=sp.DEVNULL)


def _prepare_ssh_server(d: Path) -> None:
    for key in ["host", "client"]:
        _cmd("ssh-keygen", "-q", "-N", "", "-t", "ed25519", "-f", str(d / key))
    (d / "known").write_text("[127.0.0.1]:23223 " + (d / "host.pub").read_text())
    (d / "serve.py").write_text(
        "import runpy,sys,pathlib;sys.exit(runpy.run_path('/run/writer-coordinator.py')['serve']("
        f"pathlib.Path({str(d)!r}),'socrat-2',sys.stdin.buffer,sys.stdout.buffer))"
    )
    (d / "authorized").write_text(
        f'restrict,command="/usr/bin/python3 -I {d}/serve.py" ' + (d / "client.pub").read_text()
    )
    (d / "sshd").write_text(
        "ListenAddress 127.0.0.1\nPort 23223\n"
        f"HostKey {d}/host\nAuthorizedKeysFile {d}/authorized\n"
        "UsePAM no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n"
        "PermitRootLogin forced-commands-only\nDisableForwarding yes\n"
        f"PidFile {d}/pid\n"
    )


def _wire_samples() -> dict[str, list[float]]:
    lines = (
        Path("/run/wire-samples").read_text().splitlines()
        if Path("/run/wire-samples").exists()
        else []
    )
    return {
        proto: [
            float(t)
            for row in lines
            if len(words := row.split()) == WIRE_SAMPLE_FIELD_COUNT
            for name, t, ok in [words]
            if name == proto and ok == "1"
        ]
        for proto in ("wg", "awg")
    }


def main() -> None:
    """Exercise coordinated return on the disposable workload-bearing guest."""
    if socket.gethostname() != "lima-ingress-cni-evening" or os.geteuid():
        message = "disposable guest root required"
        raise RuntimeError(message)
    os.umask(0o077)
    watchdog_class = cast(
        "type[server.Watchdog]", runpy.run_path("/run/writer-controller.py")["Watchdog"]
    )
    config = Path("/etc/homelab-vpn-failover/transition.ssh")
    config.parent.mkdir(exist_ok=True)
    k = [
        "k3s",
        "kubectl",
        "--kubeconfig=/var/tmp/real-writer.snNve0nj/k",
        "--request-timeout=3s",
        "-n",
        "nl-migration",
    ]
    d = Path(tempfile.mkdtemp(dir="/run", prefix="nl-handback-"))
    claim = d / "transition.claim"

    _prepare_ssh_server(d)
    voter = _read("systemctl", "show", "migration-voter", "-p", "MainPID", "--value")
    assert int(voter) > 1
    db = Path(sys.argv[1]) / "db/x-ui.db"
    lock = db.parent.parent / "lock"
    st = db.stat()
    lk = lock.stat()

    with (db.parent.parent / "root/app/x-ui").open("rb") as binary:
        executable = hashlib.file_digest(binary, "sha256").digest()

    def owner(pid: int) -> None:
        proc = Path("/proc", str(pid))
        assert (proc / "comm").read_text().strip() == "x-ui"
        with (proc / "exe").open("rb") as binary:
            assert hashlib.file_digest(binary, "sha256").digest() == executable
        assert any(os.path.samestat(f.stat(), st) for f in (proc / "fd").iterdir())
        assert any(
            len(t) == LOCKS_FIELD_COUNT
            and t[1:5] == ["FLOCK", "ADVISORY", "WRITE", str(pid)]
            and tuple(int(x, b) for x, b in zip(t[5].split(":"), (16, 16, 10), strict=False))
            == (os.major(lk.st_dev), os.minor(lk.st_dev), lk.st_ino)
            for t in map(str.split, Path("/proc/locks").read_text().splitlines())
        )

    def panel(pid: int) -> None:
        _cmd(
            "nsenter",
            "-t",
            str(pid),
            "-n",
            "--",
            "curl",
            "-fsS",
            "--max-time",
            "2",
            "http://127.0.0.1:2053/",
            "-o",
            "/dev/null",
        )

    def client_wire() -> None:
        if os.environ.get("LAB_NL_WIRE") == "1":
            _cmd("ip", "netns", "exec", "voter-udp", "python3", "-I", "/run/wire-peer.py")

    def handback(session: sp.Popen[bytes]) -> dict[str, object]:
        """Stop native once; a stale API running projection authorizes observation only."""

        def held() -> None:
            assert (
                session.poll() is None
                and claim.read_text() == "socrat-2\n"
                and os.path.samestat(pin, claim.stat())
            )

        pin = claim.stat()
        native = int(_read("systemctl", "show", "nl-commission-native", "-p", "MainPID", "--value"))
        waiting = json.loads(_read(*k, "get", "pod", "-l", "app=primary", "-o", "json"))["items"]
        assert len(waiting) == 1 and not waiting[0]["metadata"].get("deletionTimestamp")
        expected_uid = waiting[0]["metadata"]["uid"]
        owner(native)
        panel(native)
        client_wire()
        owner(native)
        held()
        monitor: sp.Popen[bytes] | None = None
        if os.environ.get("LAB_NL_WIRE") == "1":
            monitor = sp.Popen(
                ["ip", "netns", "exec", "voter-udp", "python3", "-I", "/run/monitor.py"]
            )

            deadline = time.monotonic() + 8
            while min(map(len, _wire_samples().values())) < WIRE_WARMUP_REPLIES:
                held()
                assert monitor.poll() is None and time.monotonic() < deadline
                time.sleep(0.1)
        start = time.monotonic()
        _cmd("systemctl", "stop", "nl-commission-native")
        assert not Path("/proc", str(native)).exists()
        candidate: Candidate | None = None
        while time.monotonic() - start < HANDBACK_TIMEOUT_SECONDS:
            held()
            pod = json.loads(_read(*k, "get", "pod", "-l", "app=primary", "-o", "json"))["items"]
            assert (
                len(pod) == 1
                and pod[0]["metadata"]["uid"] == expected_uid
                and not pod[0]["metadata"].get("deletionTimestamp")
            )
            status = pod[0]["status"].get("containerStatuses", [{}])[0]
            cid = status.get("containerID", "").removeprefix("containerd://")
            if cid and status.get("ready") and "running" in status.get("state", {}):
                info = json.loads(
                    _read(
                        "k3s",
                        "crictl",
                        "--config=/var/tmp/real-writer.snNve0nj/k3s/agent/etc/crictl.yaml",
                        "inspect",
                        cid,
                    )
                )
                pid = int(info["info"]["pid"])
                assert (
                    info["status"]["labels"]["io.kubernetes.pod.uid"] == pod[0]["metadata"]["uid"]
                )
                if pid <= 1 or info["status"]["state"] != "CONTAINER_RUNNING":
                    time.sleep(0.25)
                    continue
                proc = Path("/proc", str(pid))
                identity = (
                    pod[0]["metadata"]["uid"],
                    cid,
                    pid,
                    (proc / "stat").read_text().rsplit(")", 1)[1].split()[19],
                )
                candidate = bind_candidate(expected_uid, candidate, identity)
                if (proc / "comm").read_text().strip() != "x-ui" or not any(
                    os.path.samestat(f.stat(), st) for f in (proc / "fd").iterdir()
                ):
                    time.sleep(0.25)
                    continue
                owner(pid)
                panel(pid)
                if os.environ.get("LAB_NL_WIRE") == "1":
                    if monitor is None:
                        message = "Wire evidence requested without a pre-transfer monitor"
                        raise RuntimeError(message)
                    while not all(
                        any(t > start for t in values) for values in _wire_samples().values()
                    ):
                        held()
                        assert (
                            monitor.poll() is None
                            and time.monotonic() - start < WIRE_RETURN_TIMEOUT_SECONDS
                        )
                        time.sleep(0.1)
                    Path("/run/wire-monitor-stop").touch(exist_ok=False)
                    assert monitor.wait(WIRE_MONITOR_STOP_SECONDS) == 0
                    for proto, values in _wire_samples().items():
                        left = max(t for t in values if t <= start)
                        right = min(t for t in values if t > start)
                        print(
                            f"{proto}: bounding reply gap {right - left:.3f}s",
                            flush=True,
                        )
                client_wire()
                owner(pid)
                current = json.loads(
                    _read(
                        "k3s",
                        "crictl",
                        "--config=/var/tmp/real-writer.snNve0nj/k3s/agent/etc/crictl.yaml",
                        "inspect",
                        cid,
                    )
                )
                assert (
                    current["status"]["state"] == "CONTAINER_RUNNING"
                    and int(current["info"]["pid"]) == pid
                )
                assert (proc / "stat").read_text().rsplit(")", 1)[1].split()[19] == identity[3]
                held()
                assert (
                    _read(
                        "systemctl",
                        "show",
                        "migration-voter",
                        "-p",
                        "MainPID",
                        "--value",
                    )
                    == voter
                )
                print(
                    "Native stop request to confirmed new Pod writer and panel: "
                    f"{time.monotonic() - start:.2f}s",
                    flush=True,
                )
                held()
                assert time.monotonic() - start < HANDBACK_TIMEOUT_SECONDS
                return {"mode": "kubernetes", "warm_return": True}
            time.sleep(0.25)
        message = "handback evidence timed out; do not clear claim"
        raise RuntimeError(message)

    with config.open("x") as f:
        f.write(
            "Host vpn-transition\n HostName 127.0.0.1\n Port 23223\n User root\n"
            f" IdentityFile {d}/client\n IdentitiesOnly yes\n UserKnownHostsFile {d}/known\n"
        )
    sshd = sp.Popen(["/usr/sbin/sshd", "-D", "-f", str(d / "sshd")])
    try:
        for _ in range(50):
            if (d / "pid").exists():
                break
            time.sleep(0.05)

        def _fixture_tick(self: object) -> "dict[str, object]":
            """Route the workload-only timer onto the injected handback transfer."""
            watchdog = cast("server.Watchdog", self)
            return watchdog.coordinated_return(workload_transfer=handback)

        fixture_timer = type("FixtureTimer", (watchdog_class,), {"_voter_tick": _fixture_tick})

        w = fixture_timer({"persistent_witness": True, "timer_policy": "workload-only-v1"})
        assert w.tick() == {"mode": "kubernetes", "warm_return": True}
        assert not claim.exists()
        print("Acknowledged coordinator release after handback")
    finally:
        sshd.terminate()
        sshd.wait(5)
        config.unlink()
        if not claim.exists():
            shutil.rmtree(d)


if __name__ == "__main__":
    main()
