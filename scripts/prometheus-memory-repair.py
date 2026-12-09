#!/usr/bin/env python3
"""Reconcile ONLY Prometheus RAM admission scalars and resize its existing Pod.

No restarts, eviction, StatefulSet edits, metrics retention or storage mutation.
Run on socrat-0 with existing kubectl access. Private receipts prevent replay.
Container and status keys are looked up by name through the module constants
(CONTAINERS, NAME_KEY, CONTAINER_ID, IMAGE_KEY, READY_KEY); an Obj is one
nested object within a kubectl document, such as a Pod spec or status.
"""

import argparse
import copy
import importlib.util
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import cast

NS = "cattle-monitoring-system"
NAME = "prometheus-kube-prometheus-stack-prometheus-0"
STS = "prometheus-kube-prometheus-stack-prometheus"
POLICY = "socrat-container-resource-defaults"
PATTERN = "^prometheus\\-kube\\-prometheus\\-stack\\-prometheus$"
RECEIPT = Path.home() / ".cache/homelab-recovery/20261114-prometheus-memory"

MEMORY_FIELDS = 2
STDERR_PREFIX = 500
CONTAINERS = "containers"
NAME_KEY = "name"
CONTAINER_ID = "containerID"
IMAGE_KEY = "image"
READY_KEY = "ready"

type Doc = dict[str, object]
type Docs = list[Doc]
type Obj = dict[str, object]
type Status = dict[str, object]
type PatchOp = dict[str, object]


def meta_of(doc: Doc) -> Obj:
    """Read a document's metadata object."""
    return cast("Obj", doc["metadata"])


def spec_of(doc: Doc) -> Obj:
    """Read a document's spec object."""
    return cast("Obj", doc["spec"])


def status_of(doc: Doc) -> Obj:
    """Read a document's status object."""
    return cast("Obj", doc["status"])


def containers_of(spec: Obj) -> Docs:
    """Read the container list of a Pod or Pod-template spec."""
    return cast("Docs", spec[CONTAINERS])


def first_container(doc: Doc) -> Doc:
    """Read the first container of a Pod document returned by kubectl."""
    return containers_of(spec_of(doc))[0]


def first_image(sts: Doc) -> object:
    """Read the image of the StatefulSet's first Pod template container."""
    template = cast("Obj", spec_of(sts)["template"])
    return containers_of(spec_of(template))[0][IMAGE_KEY]


def deep_str(source: Doc | Obj, *keys: str) -> str:
    """Read one nested string scalar, refusing a malformed document."""
    value: object = source
    for key in keys:
        value = cast("Obj", value)[key]
    return cast("str", value)


def deep_obj(source: Doc | Obj, *keys: str) -> Obj:
    """Read one nested object, refusing a malformed document."""
    value: object = source
    for key in keys:
        value = cast("Obj", value)[key]
    return cast("Obj", value)


def phase_of(doc: Doc) -> object:
    """Read a Pod phase with the reviewed document's own null handling."""
    status = cast("Status", doc.get("status", {}))
    return status.get("phase")


def resize_policy(container: Doc) -> list[Obj]:
    """Read the resize policies declared for one container."""
    return cast("list[Obj]", container.get("resizePolicy", []))


def container_statuses(doc: Doc) -> list[Status]:
    """Read the per-container status entries Kubernetes reported.

    Each entry describes one container of a running Pod.
    """
    return cast("list[Status]", status_of(doc)["containerStatuses"])


def status_map(doc: Doc) -> dict[str, object]:
    """Map each container name to the container ID Kubernetes reported."""
    return {str(entry[NAME_KEY]): entry[CONTAINER_ID] for entry in container_statuses(doc)}


def require(ok: object, message: str) -> None:
    """Refuse the repair with one fixed operator message."""
    if not ok:
        raise RuntimeError(message)


def profile_end(expr: str, begin: int, end_profile: int) -> int | None:
    """Scan from the profile's opening brace and return its balanced end index.

    CEL wraps values in dyn(...), but braces and JSON string quotes stay
    balanced, so brace matching does not depend on the indentation used by
    the Ansible renderer that produced the expression.
    """
    depth, quoted, escaped = 0, False, False
    for index in range(expr.index("{", begin), end_profile):
        char = expr[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
    return None


def expression_change(expr: str) -> str:
    """Rewrite only the Prometheus RAM scalars in one profile expression.

    The reviewed profile block carries its RAM scalar exactly twice (under
    requests and limits); any other field count is refused.
    """
    needle = '"ownerPattern": dyn(' + json.dumps(PATTERN) + ")"
    require(expr.count(needle) == 1, "Prometheus profile not unique")
    start = expr.index(needle)
    next_profile = expr.find('"ownerPattern"', start + len(needle))
    end_profile = next_profile if next_profile >= 0 else len(expr)
    begin = expr.find('"prometheus": {', start, end_profile)
    require(begin >= 0, "Prometheus container profile missing")
    end = profile_end(expr, begin, end_profile)
    require(end is not None, "Unbalanced container profile")
    block = expr[begin:end]
    require(block.count('"memory"') == MEMORY_FIELDS, "Unexpected RAM fields")
    for group, old, new in [
        ("requests", "2048Mi", "3072Mi"),
        ("limits", "3072Mi", "8192Mi"),
    ]:
        pattern = r'("' + group + r'": dyn\(\{[^}]*"memory": ")([^\"]+)(")'
        found = re.search(pattern, block)
        if found is None:
            msg = "Unexpected current " + group + " RAM"
            raise RuntimeError(msg)
        require(
            found.group(2) == old,
            "Unexpected current " + group + " RAM",
        )
        block = block[: found.start(2)] + new + block[found.end(2) :]
    return expr[:begin] + block + expr[end:]


def policy_patch(policy: Doc) -> list[PatchOp]:
    """Build the compare-and-swap patch for the reviewed profiles variable.

    Each entry is one JSON Patch operation as the API server accepts it.
    """
    variables = cast("Docs", spec_of(policy)["variables"])
    indexes = [i for i, v in enumerate(variables) if v["name"] == "profiles"]
    require(len(indexes) == 1, "Profiles variable not unique")
    index = indexes[0]
    old = cast("str", variables[index]["expression"])
    new = expression_change(old)
    path = f"/spec/variables/{index}/expression"
    return [
        {"op": "test", "path": "/metadata/uid", "value": deep_str(policy, "metadata", "uid")},
        {
            "op": "test",
            "path": "/metadata/resourceVersion",
            "value": deep_str(policy, "metadata", "resourceVersion"),
        },
        {"op": "test", "path": path, "value": old},
        {"op": "replace", "path": path, "value": new},
    ]


def resize_patch(pod: Doc) -> list[PatchOp]:
    """Build the in-place resize patch for a safe Pod."""
    require(
        meta_of(pod)[NAME_KEY] == NAME and meta_of(pod)["namespace"] == NS,
        "Wrong Pod",
    )
    require(spec_of(pod)["nodeName"] == "socrat-0", "Wrong node")
    require(
        any(
            o.get("controller") and o["kind"] == "StatefulSet" and o["name"] == STS
            for o in cast("Docs", meta_of(pod)["ownerReferences"])
        ),
        "Wrong controller",
    )
    containers = containers_of(spec_of(pod))
    indexes = [i for i, c in enumerate(containers) if c["name"] == "prometheus"]
    require(len(indexes) == 1, "Prometheus container not unique")
    i = indexes[0]
    c = containers[i]
    require(
        deep_str(c, "resources", "requests", "memory") in ("2Gi", "2048Mi")
        and deep_str(c, "resources", "limits", "memory") in ("3Gi", "3072Mi"),
        "Unexpected current Pod RAM",
    )
    require(
        not any(
            entry["resourceName"] == "memory" and entry["restartPolicy"] != "NotRequired"
            for entry in resize_policy(c)
        ),
        "Memory resize would restart container",
    )
    root = f"/spec/containers/{i}/resources"
    return [
        {"op": "test", "path": "/metadata/uid", "value": deep_str(pod, "metadata", "uid")},
        {
            "op": "test",
            "path": "/metadata/resourceVersion",
            "value": deep_str(pod, "metadata", "resourceVersion"),
        },
        {"op": "test", "path": root, "value": c["resources"]},
        {"op": "replace", "path": root + "/requests/memory", "value": "3Gi"},
        {"op": "replace", "path": root + "/limits/memory", "value": "8Gi"},
    ]


def kubectl(args: list[str], data: object | None = None) -> Doc:
    """Run kubectl for one JSON document and refuse any non-zero exit.

    Only the first STDERR_PREFIX characters of stderr are kept in the failure
    message.
    """
    env = dict(os.environ, K3S_CONFIG_FILE="/dev/null")
    p = subprocess.run(
        ["kubectl", "--request-timeout=10s", *args],
        input=json.dumps(data) if data is not None else None,
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=20,
    )
    require(p.returncode == 0, "kubectl failed: " + p.stderr[:STDERR_PREFIX])
    return cast("Doc", json.loads(p.stdout))


def save(name: str, data: object) -> None:
    """Write one private receipt exactly once, durably, at mode 0600."""
    fd = os.open(RECEIPT / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as out:
        json.dump(data, out, indent=2)
        out.flush()
        os.fsync(out.fileno())
    directory = os.open(RECEIPT, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def probe(sts: Doc) -> Doc:
    """Build the throwaway Pod that proves future admission took effect."""
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": "prometheus-memory-admission-probe",
            "namespace": NS,
            "ownerReferences": [
                {
                    "apiVersion": "apps/v1",
                    "kind": "StatefulSet",
                    "name": STS,
                    "uid": deep_str(sts, "metadata", "uid"),
                    "controller": True,
                }
            ],
        },
        "spec": {
            "restartPolicy": "Never",
            "containers": [
                {
                    "name": "prometheus",
                    "image": first_image(sts),
                    "command": ["/bin/true"],
                    "resources": {
                        "requests": {"memory": "3Gi"},
                        "limits": {"memory": "8Gi"},
                    },
                }
            ],
        },
    }


def memory_capacity(node: Doc, pods: Docs) -> dict[str, int]:
    """Charge the reviewed probe reservation against node allocatable RAM."""
    budget_path = Path(__file__).with_name("check-resource-budget.py")
    spec = importlib.util.spec_from_file_location("resource_budget", budget_path)
    if spec is None or spec.loader is None:
        msg = "Cannot load the resource budget checker"
        raise RuntimeError(msg)
    budget = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(budget)
    active = [p for p in pods if phase_of(p) not in ("Succeeded", "Failed")]
    used = sum(budget.effective_requests(p)["memory"] for p in active)
    alloc = budget.quantity(deep_str(node, "status", "allocatable", "memory"))
    projected = used + budget.quantity("1Gi")
    require(projected <= alloc, "Insufficient node reservation capacity; no mutation")
    return {
        "current_requests_bytes": int(used),
        "projected_requests_bytes": int(projected),
        "allocatable_bytes": int(alloc),
        "projected_remaining_bytes": int(alloc - projected),
    }


def wait_future_admission(
    sts: Doc,
    timeout: int = 20,
) -> tuple[Doc, list[dict[str, str]]]:
    """Poll dry-run admission until the reviewed RAM scalars are applied."""
    deadline = time.monotonic() + timeout
    samples = []
    while True:
        future = kubectl(["create", "--dry-run=server", "-f", "-", "-o", "json"], probe(sts))
        ram = deep_obj(first_container(future), "resources")
        samples.append(
            {
                "request": deep_str(ram, "requests", "memory"),
                "limit": deep_str(ram, "limits", "memory"),
            }
        )
        if deep_str(ram, "requests", "memory") in ("3Gi", "3072Mi") and deep_str(
            ram,
            "limits",
            "memory",
        ) in (
            "8Gi",
            "8192Mi",
        ):
            return future, samples
        if time.monotonic() >= deadline:
            raise RuntimeError("Future-Pod admission did not converge: " + json.dumps(samples))
        time.sleep(1)


def main() -> None:
    """Preflight both API paths, then apply or report the planned repair.

    Both API paths (policy patch and Pod resize) are validated with server
    dry-runs before any mutation, because the same-Pod scheduler admits
    request growth. After preflight the Pod is re-read for a fresh
    resourceVersion and the repair refuses to proceed if the Pod or its
    current resources changed in between.
    """
    global RECEIPT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--retry-after-rollback",
        action="store_true",
        help="One reviewed retry, only after exact admission rollback and no Pod mutation",
    )
    args = parser.parse_args()
    previous = RECEIPT
    if args.retry_after_rollback:
        require(
            (previous / "admission-rolled-back.json").exists()
            and not (previous / "resize-accepted.private.json").exists(),
            "No safe rolled-back attempt",
        )
        RECEIPT = previous.with_name(previous.name + "-retry")
    require(not RECEIPT.exists(), "Prior attempt exists; inspect receipt, do not replay")
    policy = kubectl(["get", "mutatingadmissionpolicy", POLICY, "-o", "json"])
    pod = kubectl(["-n", NS, "get", "pod", NAME, "-o", "json"])
    sts = kubectl(["-n", NS, "get", "statefulset", STS, "-o", "json"])
    cr = kubectl(
        [
            "-n",
            NS,
            "get",
            "prometheus",
            "kube-prometheus-stack-prometheus",
            "-o",
            "json",
        ]
    )
    require(
        deep_str(cr, "spec", "resources", "requests", "memory") == "4Gi"
        and deep_str(cr, "spec", "resources", "limits", "memory") == "8Gi",
        "Desired Prometheus CR RAM differs",
    )
    node = kubectl(["get", "node", "socrat-0", "-o", "json"])
    listing = kubectl(
        ["get", "pods", "-A", "--field-selector=spec.nodeName=socrat-0", "-o", "json"]
    )
    pods = cast("Docs", listing["items"])
    capacity = memory_capacity(node, pods)
    if args.retry_after_rollback:
        old_policy = json.loads((previous / "before-policy.private.json").read_text())
        old_pod = json.loads((previous / "before-pod.private.json").read_text())
        require(
            deep_str(old_policy, "metadata", "uid") == deep_str(policy, "metadata", "uid")
            and old_policy["spec"] == policy["spec"],
            "Prior policy was not exactly restored",
        )
        require(
            deep_str(old_pod, "metadata", "uid") == deep_str(pod, "metadata", "uid")
            and containers_of(spec_of(old_pod)) == containers_of(spec_of(pod)),
            "Pod changed since rollback",
        )
    pp = policy_patch(policy)
    rp = resize_patch(pod)
    statuses = status_map(pod)
    require(
        all(entry[READY_KEY] for entry in container_statuses(pod)),
        "Existing Pod not ready",
    )
    kubectl(
        [
            "patch",
            "mutatingadmissionpolicy",
            POLICY,
            "--type=json",
            "-p",
            json.dumps(pp),
            "--dry-run=server",
            "-o",
            "json",
        ]
    )
    kubectl(
        [
            "-n",
            NS,
            "patch",
            "pod",
            NAME,
            "--subresource=resize",
            "--type=json",
            "-p",
            json.dumps(rp),
            "--dry-run=server",
            "-o",
            "json",
        ]
    )
    result = {
        "preflight": "accepted",
        "pod_uid": deep_str(pod, "metadata", "uid"),
        "old_limit": "3Gi",
        "new_limit": "8Gi",
        "request": "3Gi",
        "restart": False,
        "capacity": capacity,
    }
    if not args.apply:
        print(json.dumps(result))
        return
    RECEIPT.mkdir(parents=True, mode=0o700)
    RECEIPT.chmod(0o700)
    save("before-policy.private.json", policy)
    save("before-pod.private.json", pod)
    save("intent.private.json", {"policy_patch": pp, "resize_patch": rp})
    updated = kubectl(
        [
            "patch",
            "mutatingadmissionpolicy",
            POLICY,
            "--type=json",
            "-p",
            json.dumps(pp),
            "-o",
            "json",
        ]
    )
    save("policy-applied.private.json", updated)
    try:
        future, samples = wait_future_admission(sts)
        save("admission-propagation.json", samples)
    except Exception as error:
        save("admission-failed.private.json", {"error": str(error)})
        current = kubectl(["get", "mutatingadmissionpolicy", POLICY, "-o", "json"])
        reverse = copy.deepcopy(pp)
        reverse[1]["value"] = deep_str(current, "metadata", "resourceVersion")
        reverse[2]["value"], reverse[3]["value"] = pp[3]["value"], pp[2]["value"]
        kubectl(
            [
                "patch",
                "mutatingadmissionpolicy",
                POLICY,
                "--type=json",
                "-p",
                json.dumps(reverse),
                "-o",
                "json",
            ]
        )
        save("admission-rolled-back.json", {"rolled_back": True})
        raise
    save("future-admission.private.json", future)
    fresh = kubectl(["-n", NS, "get", "pod", NAME, "-o", "json"])
    require(
        deep_str(fresh, "metadata", "uid") == deep_str(pod, "metadata", "uid"),
        "Pod replaced during preflight",
    )
    rp = resize_patch(fresh)
    resized = kubectl(
        [
            "-n",
            NS,
            "patch",
            "pod",
            NAME,
            "--subresource=resize",
            "--type=json",
            "-p",
            json.dumps(rp),
            "-o",
            "json",
        ]
    )
    require(
        deep_str(resized, "metadata", "uid") == deep_str(pod, "metadata", "uid"),
        "Pod UID changed",
    )
    require(
        status_map(resized) == statuses,
        "Container identity changed; inspect immediately",
    )
    save("resize-accepted.private.json", resized)
    print(
        json.dumps(
            {
                **result,
                "applied": True,
                "future_admission": "3Gi/8Gi",
                "receipt": str(RECEIPT),
                "runtime_acceptance": "pending cgroup and telemetry verification",
            }
        )
    )


if __name__ == "__main__":
    main()
