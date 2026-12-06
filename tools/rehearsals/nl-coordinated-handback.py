"""Synthetic writer handback only: real SSH protocol, no production VPN credentials."""

import hashlib
import json
import os
import runpy
import socket
import subprocess as sp
import sys
import tempfile
import time
from pathlib import Path


def bind_candidate(expected_uid, previous, identity):
    """Once a running CRI candidate is observed, only its exec is admissible."""
    uid, cid, pid, start = identity
    if (
        uid != expected_uid
        or len(cid) != 64
        or any(c not in "0123456789abcdef" for c in cid)
        or pid <= 1
        or not start.isdecimal()
        or int(start) <= 0
        or previous not in (None, identity)
    ):
        raise RuntimeError("Unexpected or replaced handback candidate")
    return identity


def main():
    if socket.gethostname() != "lima-ingress-cni-evening" or os.geteuid():
        raise RuntimeError("disposable guest root required")
    os.umask(0o077)
    W = runpy.run_path("/run/writer-controller.py")["Watchdog"]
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

    def read(*cmd):
        return sp.check_output(cmd, text=True, timeout=5).strip()

    def cmd(*args):
        sp.run(args, check=True, timeout=10, stdout=sp.DEVNULL)

    for key in ["host", "client"]:
        cmd("ssh-keygen", "-q", "-N", "", "-t", "ed25519", "-f", str(d / key))
    (d / "known").write_text("[127.0.0.1]:23223 " + (d / "host.pub").read_text())
    (d / "serve.py").write_text(
        f"import runpy,sys,pathlib;sys.exit(runpy.run_path('/run/writer-coordinator.py')['serve'](pathlib.Path({str(d)!r}),'socrat-2',sys.stdin.buffer,sys.stdout.buffer))"
    )
    (d / "authorized").write_text(
        f'restrict,command="/usr/bin/python3 -I {d}/serve.py" '
        + (d / "client.pub").read_text()
    )
    (d / "sshd").write_text(
        f"ListenAddress 127.0.0.1\nPort 23223\nHostKey {d}/host\nAuthorizedKeysFile {d}/authorized\nUsePAM no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin forced-commands-only\nDisableForwarding yes\nPidFile {d}/pid\n"
    )
    voter = read("systemctl", "show", "migration-voter", "-p", "MainPID", "--value")
    assert int(voter) > 1
    db = Path(sys.argv[1]) / "db/x-ui.db"
    lock = db.parent.parent / "lock"
    st = db.stat()
    lk = lock.stat()

    with (db.parent.parent / "root/app/x-ui").open("rb") as binary:
        executable = hashlib.file_digest(binary, "sha256").digest()

    def owner(pid):
        proc = Path("/proc", str(pid))
        assert (proc / "comm").read_text().strip() == "x-ui"
        with (proc / "exe").open("rb") as binary:
            assert hashlib.file_digest(binary, "sha256").digest() == executable
        assert any(os.path.samestat(f.stat(), st) for f in (proc / "fd").iterdir())
        assert any(
            len(t) == 8
            and t[1:5] == ["FLOCK", "ADVISORY", "WRITE", str(pid)]
            and tuple(int(x, b) for x, b in zip(t[5].split(":"), (16, 16, 10)))
            == (os.major(lk.st_dev), os.minor(lk.st_dev), lk.st_ino)
            for t in map(str.split, Path("/proc/locks").read_text().splitlines())
        )

    def panel(pid):
        cmd(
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

    def client_wire():
        if os.environ.get("LAB_NL_WIRE") == "1":
            cmd(
                "ip", "netns", "exec", "voter-udp", "python3", "-I", "/run/wire-peer.py"
            )

    def handback(session):
        def held():
            assert (
                session.poll() is None
                and claim.read_text() == "socrat-2\n"
                and os.path.samestat(pin, claim.stat())
            )

        pin = claim.stat()
        native = int(
            read(
                "systemctl", "show", "nl-commission-native", "-p", "MainPID", "--value"
            )
        )
        waiting = json.loads(read(*k, "get", "pod", "-l", "app=primary", "-o", "json"))[
            "items"
        ]
        assert len(waiting) == 1 and not waiting[0]["metadata"].get("deletionTimestamp")
        expected_uid = waiting[0]["metadata"]["uid"]
        owner(native)
        panel(native)
        client_wire()
        owner(native)
        held()
        if os.environ.get("LAB_NL_WIRE") == "1":
            monitor = sp.Popen(
                ["ip", "netns", "exec", "voter-udp", "python3", "-I", "/run/monitor.py"]
            )

            def evidence():
                lines = (
                    Path("/run/wire-samples").read_text().splitlines()
                    if Path("/run/wire-samples").exists()
                    else []
                )
                return {
                    proto: [
                        float(t)
                        for row in lines
                        if len(words := row.split()) == 3
                        for name, t, ok in [words]
                        if name == proto and ok == "1"
                    ]
                    for proto in ("wg", "awg")
                }

            deadline = time.monotonic() + 8
            while min(map(len, evidence().values())) < 3:
                held()
                assert monitor.poll() is None and time.monotonic() < deadline
                time.sleep(0.1)
        start = time.monotonic()
        cmd("systemctl", "stop", "nl-commission-native")
        assert not Path("/proc", str(native)).exists()
        candidate = None
        while time.monotonic() - start < 55:
            held()
            pod = json.loads(read(*k, "get", "pod", "-l", "app=primary", "-o", "json"))[
                "items"
            ]
            assert (
                len(pod) == 1
                and pod[0]["metadata"]["uid"] == expected_uid
                and not pod[0]["metadata"].get("deletionTimestamp")
            )
            status = pod[0]["status"].get("containerStatuses", [{}])[0]
            cid = status.get("containerID", "").removeprefix("containerd://")
            if cid and status.get("ready") and "running" in status.get("state", {}):
                info = json.loads(
                    read(
                        "k3s",
                        "crictl",
                        "--config=/var/tmp/real-writer.snNve0nj/k3s/agent/etc/crictl.yaml",
                        "inspect",
                        cid,
                    )
                )
                pid = int(info["info"]["pid"])
                assert (
                    info["status"]["labels"]["io.kubernetes.pod.uid"]
                    == pod[0]["metadata"]["uid"]
                )
                if pid <= 1 or info["status"]["state"] != "CONTAINER_RUNNING":
                    # Stale API running projection; only observe, never repeat stop.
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
                    while not all(
                        any(t > start for t in values) for values in evidence().values()
                    ):
                        held()
                        assert monitor.poll() is None and time.monotonic() - start < 45
                        time.sleep(0.1)
                    Path("/run/wire-monitor-stop").touch(exist_ok=False)
                    assert monitor.wait(6) == 0
                    for proto, values in evidence().items():
                        left = max(t for t in values if t <= start)
                        right = min(t for t in values if t > start)
                        print(
                            f"{proto}: bounding reply gap {right - left:.3f}s",
                            flush=True,
                        )
                client_wire()
                owner(pid)
                current = json.loads(
                    read(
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
                assert (proc / "stat").read_text().rsplit(")", 1)[1].split()[
                    19
                ] == identity[3]
                held()
                assert (
                    read(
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
                    f"Native stop request to confirmed new Pod writer and panel: {time.monotonic() - start:.2f}s",
                    flush=True,
                )
                held()
                assert time.monotonic() - start < 55
                return {"mode": "kubernetes", "warm_return": True}
            time.sleep(0.25)
        raise RuntimeError("handback evidence timed out; do not clear claim")

    with config.open("x") as f:
        f.write(
            f"Host vpn-transition\n HostName 127.0.0.1\n Port 23223\n User root\n IdentityFile {d}/client\n IdentitiesOnly yes\n UserKnownHostsFile {d}/known\n"
        )
    sshd = sp.Popen(["/usr/sbin/sshd", "-D", "-f", str(d / "sshd")])
    try:
        for _ in range(50):
            if (d / "pid").exists():
                break
            time.sleep(0.05)

        class FixtureTimer(W):
            def _voter_tick(self):
                return self.coordinated_return(workload_transfer=handback)

        w = FixtureTimer(
            {"persistent_witness": True, "timer_policy": "workload-only-v1"}
        )
        assert w.tick() == {"mode": "kubernetes", "warm_return": True}
        assert not claim.exists()
        print("Acknowledged coordinator release after handback")
    finally:
        sshd.terminate()
        sshd.wait(5)
        config.unlink()
        if not claim.exists():
            import shutil

            shutil.rmtree(d)


if __name__ == "__main__":
    main()
