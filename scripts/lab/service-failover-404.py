"""Disposable Docker-only K3s failover acceptance; never consumes host kubeconfig."""

from __future__ import annotations

import functools
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

TCP_MIN_FIELDS = 4
ETCD_PORT = 2379
CONVERGE_BUDGET_SECONDS = 60
VERSION = "rancher/k3s:v1.36.5-k3s1"
WORKLOAD = "nginx:1.27-alpine"
PREFIX = "lab404-" + secrets.token_hex(5)
TOKEN = secrets.token_hex(24)
created: list[str] = []


def docker(*args: str, data: bytes | None = None, timeout: float = 30) -> bytes:
    """Run one docker CLI command and return its captured stdout.

    Failure messages never include environment, server tokens,
    kubeconfig or raw journals.
    """
    result = subprocess.run(
        ["docker", *args], input=data, capture_output=True, timeout=timeout, check=False
    )
    if result.returncode:
        msg = f"docker {args[0]} failed ({result.returncode})"
        raise RuntimeError(msg)
    return result.stdout


def shell(node: str, *cmd: str, data: bytes | None = None, timeout: float = 15) -> bytes:
    """Run one command inside the named lab node container."""
    return docker("exec", "-i", PREFIX + "-" + node, *cmd, data=data, timeout=timeout)


def kube(node: str, *cmd: str, data: bytes | None = None) -> bytes:
    """Run one kubectl command against the named lab node."""
    return shell(node, "k3s", "kubectl", "--request-timeout=4s", *cmd, data=data)


def wait(check: Callable[[], bool], seconds: float) -> bool:
    """Poll until the check returns true or the deadline expires."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            result = check()
            if result:
                return result
        except (RuntimeError, subprocess.TimeoutExpired):
            pass
        time.sleep(1)
    msg = "condition did not converge"
    raise TimeoutError(msg)


def ready(node: str) -> bool:
    """Return whether the named lab node reports cluster readiness."""
    return kube(node, "get", "--raw", "/readyz") == b"ok"


def start(name: str, flags: Sequence[str]) -> None:
    """Launch one k3s server node container into the lab network.

    Only an ephemeral private lab token is passed to these new
    containers.
    """
    ident = PREFIX + "-" + name
    args = [
        "run",
        "-d",
        "--privileged",
        "--network",
        PREFIX,
        "--hostname",
        name,
        "--network-alias",
        name,
        "--name",
        ident,
        "--tmpfs",
        "/run",
        "--tmpfs",
        "/var/run",
        "-e",
        "K3S_TOKEN",
        VERSION,
        "server",
        "--node-name",
        name,
        "--disable",
        "traefik,servicelb,metrics-server,local-storage",
        *flags,
    ]
    docker(*args, timeout=60)
    created.append(ident)


def apply(obj: dict[str, object]) -> None:
    """Apply one manifest object to the lab cluster."""
    kube("v0", "apply", "-f", "-", data=json.dumps(obj).encode())


def body() -> str:
    """Fetch the canary service response from the lab client pod."""
    return (
        kube(
            "v0",
            "exec",
            "client",
            "--",
            "wget",
            "-T",
            "2",
            "-qO-",
            "http://canary.default.svc",
        )
        .strip()
        .decode()
    )


def targets() -> set[str]:
    """Return the ready endpoint target names of the canary service."""
    data = json.loads(
        kube(
            "api",
            "get",
            "endpointslices",
            "-l",
            "kubernetes.io/service-name=canary",
            "-o",
            "json",
        )
    )
    return {
        e["targetRef"]["name"]
        for s in data["items"]
        for e in s["endpoints"]
        if e["conditions"].get("ready")
    }


def choose_peer() -> str:
    """Return the datastore peer the api node is actually connected to.

    The actually connected datastore member is tested, not merely a
    configured one.
    """
    peers = {
        docker(
            "inspect",
            "-f",
            "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
            PREFIX + "-" + n,
        )
        .decode()
        .strip()
        for n in ("v0", "v1", "v2")
    }
    for line in shell("api", "cat", "/proc/net/tcp", "/proc/net/tcp6").decode().splitlines():
        fields = line.split()
        if len(fields) < TCP_MIN_FIELDS or fields[3] != "01":
            continue
        addr, port = fields[2].split(":")
        if int(port, 16) != ETCD_PORT:
            continue
        ip = socket.inet_ntoa(bytes.fromhex(addr[-8:])[::-1])
        if ip in peers:
            return ip
    msg = "no observable active remote datastore socket; trial inconclusive"
    raise RuntimeError(msg)


def trial(mode: str) -> None:
    """Run one fault-mode trial and report convergence and watch latency.

    The watch subprocess is opened with stdout=PIPE in binary mode,
    so the reader iterates raw bytes.
    """
    kube(
        "v0",
        "patch",
        "svc",
        "canary",
        "--type=merge",
        "-p",
        '{"spec":{"selector":{"backend":"a"}}}',
    )
    wait(lambda: targets() == {"a"} and body() == "a", 90)

    def uid() -> bytes:
        return kube("v0", "get", "pod", "client", "-o", "jsonpath={.metadata.uid}")

    original_uid = uid()
    peer = choose_peer()

    def sync_sample() -> str:
        try:
            lines = (
                shell("api", "wget", "-T", "2", "-qO-", "http://127.0.0.1:10249/metrics")
                .decode()
                .splitlines()
            )
            return next(
                (
                    line
                    for line in lines
                    if line.startswith("kubeproxy_sync_proxy_rules_last_timestamp_seconds")
                    and "IPv6" not in line
                ),
                "unavailable",
            )
        except RuntimeError:
            return "unavailable"

    print(f"{mode} before: {sync_sample()}", flush=True)
    rv = kube("api", "get", "svc", "canary", "-o", "jsonpath={.metadata.resourceVersion}").decode()
    watchpath = (
        "/api/v1/namespaces/default/services?watch=1&fieldSelector=metadata.name%3Dcanary&resourceVersion="
        + rv
        + "&timeoutSeconds=65"
    )
    rule = ["OUTPUT", "-p", "tcp", "-d", peer, "--dport", "2379", "-j", mode]
    shell("api", "iptables", "-I", *rule)
    watch = subprocess.Popen(
        [
            "docker",
            "exec",
            PREFIX + "-api",
            "k3s",
            "kubectl",
            "--request-timeout=70s",
            "get",
            "--raw",
            watchpath,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        from concurrent.futures import ThreadPoolExecutor

        def see_watch() -> float:
            for line in cast("Iterable[bytes]", watch.stdout):
                obj = json.loads(line).get("object", {})
                if obj.get("spec", {}).get("selector", {}).get("backend") == "b":
                    return time.monotonic()
            msg = "new value missing from watch"
            raise RuntimeError(msg)

        starttime = time.monotonic()
        with ThreadPoolExecutor(1) as ex:
            event = ex.submit(see_watch)
            try:
                kube(
                    "v0",
                    "patch",
                    "svc",
                    "canary",
                    "--type=merge",
                    "-p",
                    '{"spec":{"selector":{"backend":"b"}}}',
                )

                def converged() -> bool:
                    fresh = (
                        kube(
                            "api",
                            "get",
                            "svc",
                            "canary",
                            "-o",
                            "jsonpath={.spec.selector.backend}",
                        )
                        == b"b"
                    )
                    return fresh and targets() == {"b"} and body() == "b" and event.done()

                wait(converged, CONVERGE_BUDGET_SECONDS)
                elapsed = time.monotonic() - starttime
                if elapsed > CONVERGE_BUDGET_SECONDS or uid() != original_uid:
                    msg = "60s or client UID acceptance failed"
                    raise RuntimeError(msg)
                counters = (
                    shell("api", "iptables", "-L", "OUTPUT", "-v", "-n", "-x").decode().splitlines()
                )
                if not any(
                    mode in row and peer in row and "dpt:2379" in row and int(row.split()[0]) > 0
                    for row in counters
                ):
                    msg = "fault rule did not observe traffic; inconclusive"
                    raise RuntimeError(msg)
                watch_seconds = event.result() - starttime
                print(
                    f"{mode}: fresh API read, EndpointSlice and same-client B "
                    f"in {elapsed:.2f}s; watch in {watch_seconds:.2f}s",
                    flush=True,
                )
            finally:
                watch.kill()
                watch.wait(timeout=5)
    finally:
        shell("api", "iptables", "-D", *rule)
        print(f"{mode} after: {sync_sample()}", flush=True)


def main() -> None:
    """Launch the disposable lab and run both failover trials.

    Context variables must not override the verified socket on
    subsequent commands.
    """
    if sys.argv[1:] != ["--local-disposable"]:
        msg = (
            "Requires --local-disposable; launches privileged containers "
            "in a dedicated local Docker VM."
        )
        raise SystemExit(msg)
    endpoint = (
        os.getenv("DOCKER_HOST")
        or docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}").decode().strip()
    )
    if not endpoint.startswith("unix://"):
        msg = "local Unix Docker socket required"
        raise SystemExit(msg)
    os.environ.pop("DOCKER_CONTEXT", None)
    os.environ["DOCKER_HOST"] = endpoint
    for image in (VERSION, WORKLOAD):
        docker("image", "inspect", image)
    os.environ["K3S_TOKEN"] = TOKEN
    docker("network", "create", PREFIX)
    try:
        start("v0", ["--cluster-init"])
        print("initializing isolated v0", flush=True)
        wait(functools.partial(ready, "v0"), 120)
        for name in ("v1", "v2", "api"):
            start(
                name,
                [
                    "--server",
                    "https://v0:6443",
                    *(["--disable-etcd"] if name == "api" else []),
                ],
            )
            wait(functools.partial(ready, name), 120)
        archive = docker("save", WORKLOAD, timeout=90)
        shell("api", "k3s", "ctr", "images", "import", "-", data=archive, timeout=120)
        for name in ("a", "b", "client"):
            apply(
                {
                    "apiVersion": "v1",
                    "kind": "Pod",
                    "metadata": {"name": name, "labels": {"backend": name}},
                    "spec": {
                        "nodeName": "api",
                        "containers": [
                            {
                                "name": "app",
                                "image": WORKLOAD,
                                "imagePullPolicy": "Never",
                                "command": [
                                    "sh",
                                    "-c",
                                    (
                                        f"echo {name} >/usr/share/nginx/html/index.html; "
                                        'exec nginx -g "daemon off;"'
                                    ),
                                ],
                            }
                        ],
                    },
                }
            )
        apply(
            {
                "apiVersion": "v1",
                "kind": "Service",
                "metadata": {"name": "canary"},
                "spec": {
                    "selector": {"backend": "a"},
                    "ports": [{"port": 80, "targetPort": 80}],
                },
            }
        )
        for mode in ("REJECT", "DROP"):
            trial(mode)
    finally:
        for name in reversed(created):
            docker("rm", "-fv", name, timeout=45)
        docker("network", "rm", PREFIX)


if __name__ == "__main__":
    main()
