"""Exercise 0/1/2 -> 0/2/4 membership, outside-HOME API writes and snapshot recovery.

Disposable isolated VM only. Synthetic K3s with external etcd processes, not the
production embedded membership mechanism. No production config or snapshots.
"""

import contextlib
import json
import os
import signal
import socket
import subprocess
import tempfile
import time
from pathlib import Path


def main():
    if socket.gethostname() != "lima-ingress-cni-evening" or os.geteuid() != 0:
        raise RuntimeError("disposable root required")
    if any(
        os.path.samefile(f"/proc/1/ns/{n}", f"/proc/self/ns/{n}")
        for n in ("net", "mnt")
    ):
        raise RuntimeError("isolated namespaces required")
    os.umask(0o077)

    def run(*cmd):
        return subprocess.check_output(
            cmd, stderr=subprocess.PIPE, timeout=40, text=True
        ).strip()

    run("mount", "--make-rprivate", "/")
    run("mount", "-t", "tmpfs", "tmpfs", "/run")
    run("ip", "link", "set", "lo", "up")
    run("ip", "link", "add", "lab0", "type", "dummy")
    run("ip", "addr", "add", "192.0.2.4/24", "dev", "lab0")
    run("ip", "link", "set", "lab0", "up")
    run("ip", "route", "add", "default", "dev", "lab0")
    for path in ("/etc/rancher", "/var/lib/rancher"):
        Path(path).mkdir(exist_ok=True, parents=True)
        run("mount", "-t", "tmpfs", "tmpfs", path)
    with (
        tempfile.TemporaryDirectory(prefix="quorum-", dir="/var/tmp") as tmp,
        contextlib.ExitStack() as stack,
    ):
        d = Path(tmp)
        procs = {}

        def stop(key):
            p = procs.pop(key, None)
            if p is not None and p.poll() is None:
                os.killpg(p.pid, signal.SIGTERM)
                try:
                    p.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    os.killpg(p.pid, signal.SIGKILL)
                    p.wait()

        def start(key, *cmd):
            log = stack.enter_context((d / (str(key) + ".log")).open("a"))
            procs[key] = subprocess.Popen(
                cmd, stdout=log, stderr=log, start_new_session=True
            )
            stack.callback(stop, key)

        def url(i, port):
            return f"http://127.0.0.{i + 10}:{port}"

        def members(ids):
            return ",".join(f"n{i}={url(i, 2380)}" for i in ids)

        def server(i, ids, state="new"):
            start(
                i,
                "etcd",
                "--name",
                f"n{i}",
                "--data-dir",
                str(d / f"data{i}"),
                "--listen-client-urls",
                url(i, 2379),
                "--advertise-client-urls",
                url(i, 2379),
                "--listen-peer-urls",
                url(i, 2380),
                "--initial-advertise-peer-urls",
                url(i, 2380),
                "--initial-cluster",
                members(ids),
                "--initial-cluster-state",
                state,
            )

        def ctl(i, *args):
            return run(
                "etcdctl",
                "--command-timeout=5s",
                "--dial-timeout=1s",
                "--endpoints=" + url(i, 2379),
                *args,
            )

        def wait(check):
            deadline = time.monotonic() + 80
            while True:
                try:
                    if check():
                        return
                except (subprocess.CalledProcessError, ConnectionError):
                    pass
                if time.monotonic() > deadline:
                    raise RuntimeError("fixture readiness deadline")
                time.sleep(0.5)

        ids = (0, 1, 2)
        for i in ids:
            server(i, ids)
        for i in ids:
            wait(lambda: "is healthy" in ctl(i, "endpoint", "health"))

        def api(endpoints, key="api"):
            start(
                key,
                "k3s",
                "server",
                "--disable-agent",
                "--data-dir",
                str(d / key),
                "--write-kubeconfig",
                str(d / "k"),
                "--disable=traefik,servicelb,metrics-server,coredns,local-storage",
                "--node-name",
                "outside-home",
                "--advertise-address=192.0.2.4",
                "--tls-san=192.0.2.4",
                "--datastore-endpoint=" + ",".join(url(i, 2379) for i in endpoints),
            )

        def k(*args):
            return run(
                "k3s",
                "kubectl",
                "--server=https://192.0.2.4:6443",
                "--kubeconfig",
                str(d / "k"),
                "--request-timeout=4s",
                *args,
            )

        api((2, 4))
        wait(lambda: k("get", "--raw=/readyz") == "ok")
        k("create", "cm", "before-loss", "--from-literal=value=original")

        def stable_voters(nodes):
            # A single successful proposal does not satisfy etcd's continuous
            # peer-connectivity requirement for strict membership changes.
            for _ in range(7):
                statuses = [
                    json.loads(ctl(n, "endpoint", "status", "-w", "json"))[0]["Status"]
                    for n in nodes
                ]
                assert (
                    len({row["leader"] for row in statuses}) == 1
                    and statuses[0]["leader"]
                )
                for n in nodes:
                    assert "is healthy" in ctl(n, "endpoint", "health")
                time.sleep(1)

        stable_voters(ids)
        ctl(2, "member", "add", "n4", "--peer-urls=" + url(4, 2380), "--learner")
        server(4, (*ids, 4), "existing")

        def membership():
            return json.loads(ctl(2, "member", "list", "-w", "json"))["members"]

        wait(
            lambda: any(
                m.get("name") == "n4" and m.get("isLearner") for m in membership()
            )
        )

        def member_id(name):
            return format(next(m["ID"] for m in membership() if m["name"] == name), "x")

        learner = member_id("n4")

        # Observe catch-up before promotion; do not loop a modifying command.
        def index(i):
            return json.loads(ctl(i, "endpoint", "status", "-w", "json"))[0]["Status"][
                "raftAppliedIndex"
            ]

        floor = index(2)
        wait(lambda: index(4) >= floor)
        time.sleep(2)
        ctl(2, "member", "promote", learner)
        for i in (*ids, 4):
            assert "is healthy" in ctl(i, "endpoint", "health")
        stable_voters((*ids, 4))
        ctl(2, "member", "remove", member_id("n1"))
        stop(1)
        assert {m["name"] for m in membership()} == {"n0", "n2", "n4"}
        stop(0)
        k("create", "cm", "after-loss", "--from-literal=value=survived")
        assert (
            k("get", "cm", "before-loss", "-o", "jsonpath={.data.value}") == "original"
        )
        snap = str(d / "snapshot.db")
        ctl(4, "snapshot", "save", snap)
        run("etcdutl", "snapshot", "status", snap, "-w", "json")
        stop("api")
        stop(2)
        stop(4)
        run(
            "etcdutl",
            "snapshot",
            "restore",
            snap,
            "--data-dir",
            str(d / "data7"),
            "--name",
            "n7",
            "--initial-advertise-peer-urls",
            url(7, 2380),
            "--initial-cluster",
            members((7,)),
        )
        server(7, (7,))
        wait(lambda: "is healthy" in ctl(7, "endpoint", "health"))
        # Reuse the synthetic server identity/token; do not import a production token.
        api((7,))
        wait(lambda: k("get", "--raw=/readyz") == "ok")
        assert (
            k("get", "cm", "after-loss", "-o", "jsonpath={.data.value}") == "survived"
        )
        k("create", "cm", "post-restore", "--from-literal=value=writable")
        print(
            "Learner promoted, old vote removed; external API wrote with HOME stopped; restored snapshot served original data and accepted a new API write."
        )


if __name__ == "__main__":
    main()
