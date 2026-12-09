#!/usr/bin/env python3
"""Bounded read-only convergence check; replica0 or old Ready Pods never pass."""

MAX_TIMEOUT_SECONDS = 1800

import argparse
import json
import shlex
import subprocess
import time
from typing import TypedDict, cast


class _ContainerStatus(TypedDict):
    ready: bool


class _PodStatus(TypedDict):
    phase: str


class _OptionalPodStatus(_PodStatus, total=False):
    conditions: list[dict[str, object]]
    containerStatuses: list[_ContainerStatus]


class _PodSpec(TypedDict):
    containers: list[object]


class _OptionalPodSpec(_PodSpec, total=False):
    nodeName: str


class _PodMetadata(TypedDict):
    deletionTimestamp: str


class _OptionalPodMetadata(_PodMetadata, total=False):
    namespace: str
    ownerReferences: list[dict[str, object]]


class _Pod(TypedDict):
    metadata: _OptionalPodMetadata
    spec: _OptionalPodSpec
    status: _OptionalPodStatus


class _DeploymentStatus(TypedDict, total=False):
    observedGeneration: int
    updatedReplicas: int
    readyReplicas: int
    replicas: int
    availableReplicas: int
    unavailableReplicas: int


class _OptionalDeploymentSpec(_OptionalPodSpec, total=False):
    replicas: int
    selector: dict[str, object]


class _OptionalDeploymentMetadata(_OptionalPodMetadata, total=False):
    generation: int
    annotations: dict[str, str]


class _Deployment(TypedDict):
    spec: _OptionalDeploymentSpec
    status: _DeploymentStatus
    metadata: _OptionalDeploymentMetadata


class _WorkloadMetadata(TypedDict, total=False):
    uid: str
    annotations: dict[str, str]
    ownerReferences: list[dict[str, object]]


class _Workload(TypedDict):
    metadata: _WorkloadMetadata


def _g(value: object) -> dict[str, object]:
    """Narrow one decoded Kubernetes object to its mapping."""
    return cast("dict[str, object]", value)


def _pod_ready(pod: _Pod, node: str) -> bool:
    """Report whether one Pod is Running, Ready and pinned to the target node."""
    if pod["metadata"].get("deletionTimestamp") or pod["spec"].get("nodeName") != node:
        return False
    state = pod["status"]
    if state.get("phase") != "Running" or not any(
        c.get("type") == "Ready" and c.get("status") == "True" for c in state.get("conditions", [])
    ):
        return False
    states = state.get("containerStatuses", [])
    return len(states) == len(pod["spec"]["containers"]) and all(c.get("ready") for c in states)


def converged(deployment: _Deployment, pods: list[_Pod], node: str, replicas: int = 1) -> bool:
    """Perform the converged operation."""
    spec, status = deployment["spec"], deployment["status"]
    generation = deployment["metadata"]["generation"]
    return (
        replicas >= 1
        and spec.get("replicas") == replicas
        and status.get("observedGeneration", 0) >= generation
        and status.get("updatedReplicas", 0) == replicas
        and status.get("readyReplicas", 0) == replicas
        and status.get("replicas", 0) == replicas
        and status.get("availableReplicas", 0) == replicas
        and not status.get("unavailableReplicas", 0)
        and len(pods) == replicas
        and all(_pod_ready(pod, node) for pod in pods)
    )


def owned_by_current_revision(
    deployment: _Deployment, replica_sets: list[_Workload], pods: list[_Pod]
) -> bool:
    """Label match and old ReplicaSet ownership alone do not prove current rollout."""
    uid = deployment["metadata"].get("uid")
    revision = (
        deployment["metadata"].get("annotations", {}).get("deployment.kubernetes.io/revision")
    )
    if not uid or not revision or not pods:
        return False
    owned_uid = str(uid)

    def controller(obj: "_Pod | _Workload", kind: str, expected: set[str]) -> bool:
        """Check that one object has exactly one reviewed controller owner."""
        owners = [o for o in obj["metadata"].get("ownerReferences", []) if o.get("controller")]
        return (
            len(owners) == 1 and owners[0].get("kind") == kind and owners[0].get("uid") in expected
        )

    owned = {
        r["metadata"]["uid"]
        for r in replica_sets
        if r["metadata"].get("uid")
        and controller(r, "Deployment", {owned_uid})
        and r["metadata"].get("annotations", {}).get("deployment.kubernetes.io/revision")
        == revision
    }
    return all(controller(pod, "ReplicaSet", owned) for pod in pods)


def main() -> None:
    """Run the command-line entry point.

    Ownership is validated as well as labels: a manually labelled
    Pod is not proof.
    """
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--namespace", required=True)
    p.add_argument("--deployment", required=True)
    p.add_argument("--node", required=True)
    p.add_argument("--host", default="socrat-0")
    p.add_argument(
        "--local",
        action="store_true",
        help=(
            "Read Kubernetes on this host without nested SSH; intended for Ansible script transport"
        ),
    )
    p.add_argument("--kubeconfig", default="/etc/rancher/k3s/k3s.yaml")
    p.add_argument("--timeout", type=int, default=300)
    args = p.parse_args()
    if args.timeout < 1 or args.timeout > MAX_TIMEOUT_SECONDS:
        msg = "timeout must be 1..1800 seconds"
        p.error(msg)
    deadline = time.monotonic() + args.timeout

    def get(kind: str, *extra: str) -> "dict[str, object]":
        """Read one live Kubernetes object kind over the reviewed transport."""
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            msg = "Placement did not converge before deadline"
            raise TimeoutError(msg)
        command = [
            "kubectl",
            "--kubeconfig=" + args.kubeconfig,
            "--request-timeout=15s",
            "-n",
            args.namespace,
            "get",
            kind,
            *extra,
            "-o",
            "json",
        ]
        transport = (
            command
            if args.local
            else [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=10",
                args.host,
                shlex.join(command),
            ]
        )
        result = subprocess.run(
            transport, capture_output=True, text=True, timeout=min(remaining, 25), check=False
        )
        if result.returncode:
            msg = "Read-only Kubernetes inspection failed; inspect transport privately"
            raise RuntimeError(msg)
        return cast("dict[str, object]", json.loads(result.stdout))

    while time.monotonic() < deadline:
        d = cast("_Deployment", get("deployment", args.deployment))
        selector = d["spec"]["selector"]
        if selector.get("matchExpressions"):
            msg = "Complex selector unsupported; refusing partial ownership check"
            raise ValueError(msg)
        match_labels = cast("dict[str, str]", selector["matchLabels"])
        labels = ",".join(k + "=" + v for k, v in sorted(match_labels.items()))
        pods = cast("list[_Pod]", _g(get("pods", "-l", labels))["items"])
        if converged(d, pods, args.node):
            sets = cast("list[_Workload]", _g(get("replicasets", "-l", labels))["items"])
            if not owned_by_current_revision(d, sets, pods):
                msg = "Ready Pod not owned by target Deployment"
                raise ValueError(msg)
            print(
                f"{args.deployment}: one Ready owned Pod on {args.node}; "
                "observed desired generation"
            )
            return
        time.sleep(min(2, max(0, deadline - time.monotonic())))
    msg = "Placement did not converge before deadline; not accepted"
    raise TimeoutError(msg)


if __name__ == "__main__":
    main()
