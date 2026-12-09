#!/usr/bin/env python3
"""Read-only, conservative staging-capacity gate; never authorizes production cutover."""

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
MIB = 1024**2
GIB = 1024**3
PROBE = """import json,os
m=dict(line.split(':',1) for line in open('/proc/meminfo'))
p='/var/lib/rancher/k3s/storage'
d=os.statvfs(p)
print(json.dumps({'availableMemoryBytes':int(m['MemAvailable'].split()[0])*1024,'diskAvailableBytes':d.f_bavail*d.f_frsize,'diskTotalBytes':d.f_blocks*d.f_frsize,'storagePath':p}))
"""


def _g(value: object) -> "dict[str, object]":
    """Narrow one decoded JSON value to its mapping."""
    return cast("dict[str, object]", value)


def quantity(value: object) -> int:
    """Parse one Kubernetes resource quantity into its byte amount."""
    value = str(value)
    for suffix, factor in [
        ("Ki", 1024),
        ("Mi", MIB),
        ("Gi", GIB),
        ("Ti", 1024**4),
        ("K", 1000),
        ("M", 1000**2),
        ("G", 1000**3),
        ("T", 1000**4),
        ("m", 0.001),
    ]:
        if value.endswith(suffix):
            return int(Decimal(value[: -len(suffix)]) * Decimal(str(factor)))
    return int(Decimal(value))


def requested_memory(pod: "dict[str, object]") -> int:
    """Sum every container's memory request, including init and restartable ones.

    Intentionally conservative: all init containers, including
    restartable sidecars, are summed instead of underestimating
    their maximum concurrent startup usage.
    """
    spec = _g(pod["spec"])
    containers = [
        *cast("list[dict[str, object]]", spec.get("containers", [])),
        *cast("list[dict[str, object]]", spec.get("initContainers", [])),
    ]
    total = 0
    for container in containers:
        total += quantity(
            _g(_g(container.get("resources", {})).get("requests", {})).get("memory", 0)
        )
    total += quantity(_g(spec.get("overhead", {})).get("memory", 0))
    pod_requests = _g(_g(spec.get("resources", {})).get("requests", {}))
    return max(total, quantity(pod_requests.get("memory", 0)))


def ssh(policy: "dict[str, object]", node: str, command: str) -> str:
    """Run one read-only command on a reviewed node over SSH."""
    node_policy = _g(_g(policy["nodes"])[node])
    return subprocess.check_output(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            *cast("list[str]", node_policy["ssh"]),
            command,
        ],
        text=True,
        timeout=90,
    )


def collect(policy: "dict[str, object]") -> object:
    """Collect the read-only per-node capacity inventory.

    Pod specs are retrieved remotely, but only per-node aggregate
    reservations are emitted.
    """
    import shlex

    hosts = {
        node: json.loads(ssh(policy, node, "python3 -c " + shlex.quote(PROBE)))
        for node in _g(policy["nodes"])
    }
    kube = "env K3S_CONFIG_FILE=/dev/null kubectl --kubeconfig /etc/rancher/k3s/k3s.yaml "
    nodes = json.loads(ssh(policy, "socrat-0", kube + "get nodes -o json"))
    pods = json.loads(ssh(policy, "socrat-0", kube + "get pods -A -o json"))
    for node in nodes["items"]:
        name = node["metadata"]["name"]
        if name not in hosts:
            continue
        conditions = {c["type"]: c["status"] for c in node["status"]["conditions"]}
        hosts[name].update(
            {
                "ready": conditions.get("Ready") == "True",
                "pressures": [
                    c
                    for c in ["MemoryPressure", "DiskPressure", "PIDPressure"]
                    if conditions.get(c) != "False"
                ],
                "unschedulable": node["spec"].get("unschedulable", False),
                "taints": node["spec"].get("taints", []),
                "allocatableMemoryBytes": quantity(node["status"]["allocatable"]["memory"]),
                "requestedMemoryBytes": sum(
                    requested_memory(p)
                    for p in pods["items"]
                    if p["spec"].get("nodeName") == name
                    and p.get("status", {}).get("phase") not in ["Succeeded", "Failed"]
                ),
            }
        )
    return {
        "schemaVersion": 1,
        "collectedAt": datetime.now(UTC).isoformat(),
        "nodes": hosts,
    }


def check(
    policy: "dict[str, object]",
    observation: "dict[str, object]",
    otel: "dict[str, object]",
    now: datetime | None = None,
) -> "dict[str, object]":
    """Check the staged nodes against the reviewed capacity policy."""
    moment = now or datetime.now(UTC)
    collected_at = datetime.fromisoformat(cast("str", observation["collectedAt"]))
    age = (moment - collected_at).total_seconds()
    if age < 0 or age > cast("int", policy["maximumObservationAgeSeconds"]):
        msg = "Observation is stale or future-dated"
        raise ValueError(msg)
    results: dict[str, object] = {}
    for name, plan_object in _g(policy["nodes"]).items():
        plan = _g(plan_object)
        node = _g(_g(observation["nodes"])[name])
        otel_reserved = _g(_g(otel.get("nodes", {})).get(name, {})).get("components", {})
        future = max(
            cast("int", _g(policy["reservedExternalMemoryMiB"])[name]) * MIB,
            sum(cast("list[int]", _g(otel_reserved).values())),
        )
        additions = sum(cast("list[int]", _g(plan["componentsMiB"]).values())) * MIB
        reserve = cast("int", policy["hostReserveMiB"]) * MIB
        required = additions + future + reserve
        reasons = []
        if not node["ready"] or node["unschedulable"] or node["pressures"]:
            reasons.append("node-unhealthy-or-unschedulable")
        tainted = any(
            cast("dict[str, object]", t)["effect"] in ["NoSchedule", "NoExecute"]
            for t in cast("list[object]", node["taints"])
        )
        if tainted:
            reasons.append("untolerated-taint")
        available = cast("int", node["availableMemoryBytes"])
        allocatable = cast("int", node["allocatableMemoryBytes"])
        requested = cast("int", node["requestedMemoryBytes"])
        if available < required:
            reasons.append("physical-memory")
        if allocatable - requested < additions + future:
            reasons.append("scheduler-memory")
        free_after = (
            cast("int", node["diskAvailableBytes"]) - cast("int", plan["additionalDiskGiB"]) * GIB
        )
        disk_reserve = max(
            cast("int", plan["minimumFreeDiskGiB"]) * GIB,
            cast("int", node["diskTotalBytes"]) * cast("float", policy["minimumFreeDiskFraction"]),
        )
        if free_after < disk_reserve:
            reasons.append("disk-reserve")
        results[name] = {
            "passed": not reasons,
            "blockers": reasons,
            "harborAdditionalMiB": additions // MIB,
            "otelReservedMiB": future // MIB,
            "requiredAvailableMiB": required // MIB,
            "observedAvailableMiB": available // MIB,
            "schedulerFreeMiB": (allocatable - requested) // MIB,
            "diskFreeAfterStagingGiB": round(free_after / GIB, 1),
        }
    return {
        "passed": all(_g(n)["passed"] for n in results.values()),
        "nodes": results,
        "cutoverAuthorized": False,
        "scope": (
            "Conservative staging gate only; no N-1, IOPS, latency, CPU, or restore certification"
        ),
    }


def save_exclusive(path: Path, obj: object) -> None:
    """Write the save exclusive output."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(obj, f, indent=2)
        f.write("\n")


def main() -> int:
    """Run the command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["collect", "check"])
    parser.add_argument("--policy", type=Path, default=ROOT / "deploy/harbor/ha-policy.json")
    parser.add_argument("--inventory", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    policy = json.loads(args.policy.read_text())
    if args.action == "collect":
        result = collect(policy)
    else:
        if args.inventory is None:
            parser.error("--inventory is required for check")
        otel_file = ROOT / cast("str", policy["otelPolicy"])
        result = check(
            policy,
            json.loads(args.inventory.read_text()),
            json.loads(otel_file.read_text()) if otel_file.exists() else {"nodes": {}},
        )
    save_exclusive(args.output, result)
    if args.action == "check":
        print(json.dumps(result, indent=2))
        return 0 if _g(result)["passed"] else 1
    print("Read-only capacity inventory saved; no credentials or application logs collected.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as exc:
        print("Preflight failed: " + str(exc), file=sys.stderr)
        sys.exit(2)
