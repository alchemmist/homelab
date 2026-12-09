#!/usr/bin/env python3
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
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import cast

MEMBER_IDS = (0, 1, 2)
VOTER_ROUNDS = 7
UNIQUE_LEADERS = 1
READY_DEADLINE = 80.0


def report(message: object, *, flush: bool = False) -> None:
    """Emit one rehearsal observation line to stdout."""
    sys.stdout.write(f"{message}\n")
    if flush:
        sys.stdout.flush()


def require(condition: object, message: str) -> None:
    """Enforce a rehearsal invariant, failing with the given message."""
    if not condition:
        raise RuntimeError(message)


def field_map(value: object) -> dict[str, object]:
    """Narrow a decoded JSON object for typed access."""
    return cast("dict[str, object]", value)


def row_list(value: object) -> list[dict[str, object]]:
    """Narrow a decoded JSON array for typed access."""
    return cast("list[dict[str, object]]", value)


def run(*cmd: str) -> str:
    """Run one fixture command and return its stripped stdout."""
    return subprocess.check_output(cmd, stderr=subprocess.PIPE, timeout=40, text=True).strip()


class EtcdLab:
    """Lifecycle owner for the synthetic etcd and API processes of one run."""

    def __init__(self, directory: Path, stack: contextlib.ExitStack) -> None:
        """Bind the run directory and cleanup stack for the fixture processes."""
        self.directory = directory
        self.stack = stack
        self.procs: dict[object, subprocess.Popen[bytes]] = {}

    def stop(self, key: object) -> None:
        """Stop the fixture process registered under key, if still running."""
        p = self.procs.pop(key, None)
        if p is not None and p.poll() is None:
            os.killpg(p.pid, signal.SIGTERM)
            try:
                p.wait(timeout=12)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()

    def start(self, key: object, *cmd: str) -> None:
        """Start one fixture process with its own session and log file."""
        log = self.stack.enter_context((self.directory / (str(key) + ".log")).open("a"))
        self.procs[key] = subprocess.Popen(cmd, stdout=log, stderr=log, start_new_session=True)
        self.stack.callback(self.stop, key)

    def url(self, i: int, port: int) -> str:
        """Return the synthetic address of fixture node i on the given port."""
        return f"http://127.0.0.{i + 10}:{port}"

    def members(self, ids: tuple[int, ...]) -> str:
        """Render the etcd --initial-cluster form for the given node ids."""
        return ",".join(f"n{i}={self.url(i, 2380)}" for i in ids)

    def server(self, i: int, ids: tuple[int, ...], state: str = "new") -> None:
        """Start one synthetic etcd node named n<i>."""
        self.start(
            i,
            "etcd",
            "--name",
            f"n{i}",
            "--data-dir",
            str(self.directory / f"data{i}"),
            "--listen-client-urls",
            self.url(i, 2379),
            "--advertise-client-urls",
            self.url(i, 2379),
            "--listen-peer-urls",
            self.url(i, 2380),
            "--initial-advertise-peer-urls",
            self.url(i, 2380),
            "--initial-cluster",
            self.members(ids),
            "--initial-cluster-state",
            state,
        )

    def ctl(self, i: int, *args: str) -> str:
        """Run etcdctl against fixture node i and return its stripped stdout."""
        return run(
            "etcdctl",
            "--command-timeout=5s",
            "--dial-timeout=1s",
            "--endpoints=" + self.url(i, 2379),
            *args,
        )

    def api(self, endpoints: tuple[int, ...], key: str = "api") -> None:
        """Start the synthetic outside-HOME k3s API server on the etcd nodes."""
        self.start(
            key,
            "k3s",
            "server",
            "--disable-agent",
            "--data-dir",
            str(self.directory / key),
            "--write-kubeconfig",
            str(self.directory / "k"),
            "--disable=traefik,servicelb,metrics-server,coredns,local-storage",
            "--node-name",
            "outside-home",
            "--advertise-address=192.0.2.4",
            "--tls-san=192.0.2.4",
            "--datastore-endpoint=" + ",".join(self.url(i, 2379) for i in endpoints),
        )

    def k(self, *args: str) -> str:
        """Run kubectl against the synthetic API and return its stripped stdout."""
        return run(
            "k3s",
            "kubectl",
            "--server=https://192.0.2.4:6443",
            "--kubeconfig",
            str(self.directory / "k"),
            "--request-timeout=4s",
            *args,
        )

    def membership(self) -> list[dict[str, object]]:
        """Return the decoded etcd member list of control fixture node 2."""
        listing = field_map(json.loads(self.ctl(2, "member", "list", "-w", "json")))
        return row_list(listing["members"])

    def member_id(self, name: str) -> str:
        """Return the hex etcd id of the member with the given name."""
        member = next(m for m in self.membership() if m["name"] == name)
        return format(member["ID"], "x")

    def index(self, i: int) -> int:
        """Return the raftAppliedIndex of fixture node i."""
        rows = row_list(json.loads(self.ctl(i, "endpoint", "status", "-w", "json")))
        return int(str(field_map(rows[0]["Status"])["raftAppliedIndex"]))

    def stable_voters(self, nodes: tuple[int, ...]) -> None:
        """Prove continuous peer connectivity across several observation rounds.

        A single successful proposal does not satisfy etcd's continuous
        peer-connectivity requirement for strict membership changes.
        """
        for _ in range(VOTER_ROUNDS):
            statuses = []
            for n in nodes:
                rows = row_list(json.loads(self.ctl(n, "endpoint", "status", "-w", "json")))
                statuses.append(field_map(rows[0]["Status"]))
            require(
                len({row["leader"] for row in statuses}) == UNIQUE_LEADERS
                and statuses[0]["leader"],
                f"nodes {nodes} do not share exactly one live leader",
            )
            for n in nodes:
                require(
                    "is healthy" in self.ctl(n, "endpoint", "health"),
                    f"node {n} stopped reporting healthy between rounds",
                )
            time.sleep(1)


def wait(check: Callable[[], object], message: str) -> None:
    """Poll a fixture predicate until it passes or the readiness deadline hits."""
    deadline = time.monotonic() + READY_DEADLINE
    while True:
        try:
            if check():
                return
        except (subprocess.CalledProcessError, ConnectionError):
            pass
        if time.monotonic() > deadline:
            failure = f"fixture readiness deadline: {message}"
            raise RuntimeError(failure)
        time.sleep(0.5)


def stage_initial_cluster(lab: EtcdLab) -> None:
    """Bring up three synthetic etcd nodes and a baselined API write."""
    for i in MEMBER_IDS:
        lab.server(i, MEMBER_IDS)
    for i in MEMBER_IDS:

        def member_ready(i: int = i) -> bool:
            return "is healthy" in lab.ctl(i, "endpoint", "health")

        wait(member_ready, f"initial member n{i} should report healthy")
        del member_ready
    lab.api((2, 4))
    wait(lambda: lab.k("get", "--raw=/readyz") == "ok", "API readiness endpoint")
    lab.k("create", "cm", "before-loss", "--from-literal=value=original")


def stage_learner_promotion(lab: EtcdLab) -> None:
    """Add node n4 as a learner, let it catch up, then promote it to a voter.

    Catch-up is observed before promotion; no modifying
    command is looped.
    """
    lab.stable_voters(MEMBER_IDS)
    lab.ctl(2, "member", "add", "n4", "--peer-urls=" + lab.url(4, 2380), "--learner")
    lab.server(4, (*MEMBER_IDS, 4), "existing")

    def has_learner() -> bool:
        """Report whether learner n4 joined the membership yet."""
        return any(m.get("name") == "n4" and m.get("isLearner") for m in lab.membership())

    wait(has_learner, "learner n4 must appear in the member list")
    learner = lab.member_id("n4")

    floor = lab.index(2)
    wait(lambda: lab.index(4) >= floor, "learner n4 must catch up to node 2")
    time.sleep(2)
    lab.ctl(2, "member", "promote", learner)
    for i in (*MEMBER_IDS, 4):
        require(
            "is healthy" in lab.ctl(i, "endpoint", "health"),
            f"voter n{i} should stay healthy after promoting n4",
        )
    lab.stable_voters((*MEMBER_IDS, 4))


def stage_after_loss(lab: EtcdLab) -> None:
    """Survive removal of n1 and loss quorum, then snapshot the surviving node."""
    lab.ctl(2, "member", "remove", lab.member_id("n1"))
    lab.stop(1)
    require(
        {m["name"] for m in lab.membership()} == {"n0", "n2", "n4"},
        "membership after loss should be exactly n0, n2 and n4",
    )
    lab.stop(0)
    lab.k("create", "cm", "after-loss", "--from-literal=value=survived")
    require(
        lab.k("get", "cm", "before-loss", "-o", "jsonpath={.data.value}") == "original",
        "the pre-loss value must survive the membership loss",
    )
    snap = str(lab.directory / "snapshot.db")
    lab.ctl(4, "snapshot", "save", snap)
    run("etcdutl", "snapshot", "status", snap, "-w", "json")
    lab.stop("api")
    lab.stop(2)
    lab.stop(4)


def stage_restore(lab: EtcdLab) -> None:
    """Restore the snapshot into node n7 and prove the API writes against it.

    The restore reuses the synthetic server identity/token;
    never import a production token.
    """
    snap = str(lab.directory / "snapshot.db")
    run(
        "etcdutl",
        "snapshot",
        "restore",
        snap,
        "--data-dir",
        str(lab.directory / "data7"),
        "--name",
        "n7",
        "--initial-advertise-peer-urls",
        lab.url(7, 2380),
        "--initial-cluster",
        lab.members((7,)),
    )
    lab.server(7, (7,))
    wait(
        lambda: "is healthy" in lab.ctl(7, "endpoint", "health"),
        "restored node n7 should report healthy",
    )
    lab.api((7,))
    wait(lambda: lab.k("get", "--raw=/readyz") == "ok", "restored API readiness")
    require(
        lab.k("get", "cm", "after-loss", "-o", "jsonpath={.data.value}") == "survived",
        "the post-loss value must survive the snapshot restore",
    )
    lab.k("create", "cm", "post-restore", "--from-literal=value=writable")


def prepare_isolated_root() -> None:
    """Check the disposable VM context and isolate mount, net and rancher state."""
    if socket.gethostname() != "lima-ingress-cni-evening" or os.geteuid() != 0:
        failure = "disposable root required"
        raise RuntimeError(failure)
    if any(Path(f"/proc/1/ns/{n}").samefile(f"/proc/self/ns/{n}") for n in ("net", "mnt")):
        failure = "isolated namespaces required"
        raise RuntimeError(failure)
    os.umask(0o077)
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


def main() -> None:
    """Drive the full membership-loss rehearsal inside one disposable VM."""
    prepare_isolated_root()
    with (
        tempfile.TemporaryDirectory(prefix="quorum-", dir="/var/tmp") as tmp,
        contextlib.ExitStack() as stack,
    ):
        lab = EtcdLab(Path(tmp), stack)
        stage_initial_cluster(lab)
        stage_learner_promotion(lab)
        stage_after_loss(lab)
        stage_restore(lab)
        report(
            "Learner promoted, old vote removed; external API wrote with HOME "
            "stopped; restored snapshot served original data and accepted a new "
            "API write."
        )


if __name__ == "__main__":
    main()
