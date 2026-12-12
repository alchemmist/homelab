"""Report pods whose resources deviate from their assigned profile."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence
    from typing import Literal, NotRequired, TypedDict

    class OwnerReference(TypedDict):
        """Controller identity used to match a replacement to its workload."""

        kind: str
        uid: str
        name: str
        controller: NotRequired[bool]

    class Metadata(TypedDict):
        """Pod identity and ownership fields read from a PodList."""

        namespace: str
        name: str
        uid: str
        ownerReferences: NotRequired[list[OwnerReference]]
        annotations: NotRequired[dict[str, str]]
        deletionTimestamp: NotRequired[str]

    class Container(TypedDict):
        """Container fields shared by live pods and dry-run probes."""

        name: str
        image: NotRequired[str]
        resources: NotRequired[dict[str, dict[str, object]]]

    class PodSpec(TypedDict, total=False):
        """Container lists and scheduling fields used by the policy."""

        nodeName: str
        nodeSelector: dict[str, str]
        containers: list[Container]
        initContainers: list[Container]
        restartPolicy: str

    class PodStatus(TypedDict, total=False):
        """Phase and readiness signals used during replacement."""

        phase: str
        conditions: list[dict[str, str]]

    class Pod(TypedDict):
        """Subset of a live PodList item consumed by the rollout."""

        metadata: Metadata
        spec: NotRequired[PodSpec]
        status: NotRequired[PodStatus]

    class ResourceProfile(TypedDict):
        """Desired quantities for a single container after profile validation."""

        requests: dict[str, object]
        limits: dict[str, object]
        removeCpuLimit: NotRequired[bool]

    class Profile(TypedDict):
        """Validated profile keyed by namespace, owner kind, and name pattern."""

        namespace: str
        ownerKind: str
        ownerPattern: str
        containers: dict[str, ResourceProfile]
        nodeSelector: NotRequired[dict[str, str]]


CONTAINER_KINDS: tuple[Literal["containers"], Literal["initContainers"]] = (
    "containers",
    "initContainers",
)
RESOURCE_MODES: tuple[Literal["requests"], Literal["limits"]] = ("requests", "limits")

RESOURCE_NAMES = ("cpu", "memory", "ephemeral-storage")
LIMIT_RESOURCE_NAMES = ("memory", "ephemeral-storage")
LABEL_KEY_MAX_PARTS = 2
LABEL_NAME_MAX_CHARS = 63
DNS_PREFIX_MAX_CHARS = 253
LABEL_NAME = re.compile(r"^[A-Za-z0-9](?:[-_.A-Za-z0-9]*[A-Za-z0-9])?$")
DNS_LABEL = re.compile(r"^[a-z0-9](?:[-a-z0-9]*[a-z0-9])?$")
SUPPORTED_OWNERS = {"ReplicaSet", "DaemonSet", "StatefulSet"}
QUANTITY = re.compile(
    r"^([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+))([eE][+-]?[0-9]+|[numkKMGTP E]i?)?$".replace(" ", "")
)


def quantity(value: object) -> Decimal:
    """Document the quantity operation."""
    match = QUANTITY.fullmatch(str(value)) if value is not None else None
    if not match:
        raise ValueError("Invalid resource quantity: " + str(value))
    number = Decimal(match.group(1))
    suffix = match.group(2) or ""
    if suffix.startswith(("e", "E")) and len(suffix) > 1 and suffix[1] in "+-0123456789":
        return number * Decimal(10) ** int(suffix[1:])
    if suffix.endswith("i"):
        return number * Decimal(1024) ** ("KMGTPE".index(suffix[0]) + 1)
    powers = {
        "": 0,
        "n": -9,
        "u": -6,
        "m": -3,
        "k": 3,
        "K": 3,
        "M": 6,
        "G": 9,
        "T": 12,
        "P": 15,
        "E": 18,
    }
    if suffix not in powers:
        raise ValueError("Invalid resource suffix: " + suffix)
    return number * Decimal(10) ** powers[suffix]


def positive(value: object) -> bool:
    """Document the positive operation."""
    try:
        return quantity(value) > 0
    except (ValueError, InvalidOperation):
        return False


def validate_node_selector(selector: object) -> None:
    """Document the validate node selector operation."""
    if not isinstance(selector, dict):
        message = "nodeSelector must be a string map"
        raise ValueError(message)
    for key, value in selector.items():
        if not isinstance(key, str) or not isinstance(value, str):
            message = "nodeSelector must be a string map"
            raise ValueError(message)
        parts = key.split("/")
        name = parts[-1]
        if (
            len(parts) > LABEL_KEY_MAX_PARTS
            or not 1 <= len(name) <= LABEL_NAME_MAX_CHARS
            or not LABEL_NAME.fullmatch(name)
        ):
            raise ValueError("Invalid nodeSelector label key: " + key)
        if len(parts) == LABEL_KEY_MAX_PARTS:
            prefix = parts[0]
            if (
                not prefix
                or len(prefix) > DNS_PREFIX_MAX_CHARS
                or any(
                    not 1 <= len(part) <= LABEL_NAME_MAX_CHARS or not DNS_LABEL.fullmatch(part)
                    for part in prefix.split(".")
                )
            ):
                raise ValueError("Invalid nodeSelector label prefix: " + key)
        if len(value) > LABEL_NAME_MAX_CHARS or (value and not LABEL_NAME.fullmatch(value)):
            raise ValueError("Invalid nodeSelector label value: " + value)


def _validate_container_resources(resources: dict[str, object]) -> None:
    """Validate one profiled container's requests/limits, including CPU handling."""
    if not isinstance(resources.get("removeCpuLimit", False), bool):
        message = "removeCpuLimit must be boolean"
        raise ValueError(message)
    requests = cast("dict[str, object]", resources.get("requests", {}))
    limits = cast("dict[str, object]", resources.get("limits", {}))
    if resources.get("removeCpuLimit") and "cpu" in limits:
        message = "Cannot remove and set CPU limit together"
        raise ValueError(message)
    if not resources.get("removeCpuLimit") and "cpu" not in limits:
        message = "Profile must set CPU limit or explicitly remove it"
        raise ValueError(message)
    for resource in RESOURCE_NAMES:
        if not positive(requests.get(resource)):
            raise ValueError("Profile must specify positive requests/" + resource)
    for resource in LIMIT_RESOURCE_NAMES:
        if not positive(limits.get(resource)):
            raise ValueError("Profile must specify positive limits/" + resource)
    _validate_limit_values(requests, limits)


def _validate_limit_values(requests: dict[str, object], limits: dict[str, object]) -> None:
    """Reject unknown, nonpositive, or request-exceeding profile limits."""
    for resource, limit in limits.items():
        if resource not in RESOURCE_NAMES or not positive(limit):
            raise ValueError("Invalid profile limit: " + resource)
        if quantity(requests[resource]) > quantity(limit):
            raise ValueError("Profile request exceeds limit: " + resource)


def _validate_profile(profile: dict[str, object]) -> None:
    """Validate one resource profile entry and its container resources."""
    if not all(
        isinstance(profile.get(key), str) and profile[key]
        for key in ("namespace", "ownerKind", "ownerPattern")
    ):
        message = "Profile requires namespace, ownerKind, and ownerPattern"
        raise ValueError(message)
    validate_node_selector(profile.get("nodeSelector", {}))
    pattern = cast("str", profile["ownerPattern"])
    if not pattern.startswith("^") or not pattern.endswith("$"):
        message = "Profile ownerPattern must be anchored with ^ and $"
        raise ValueError(message)
    re.compile(pattern)
    if not isinstance(profile.get("containers"), dict) or not profile["containers"]:
        message = "Profile requires a nonempty containers map"
        raise ValueError(message)
    for resources in cast("dict[str, dict[str, object]]", profile["containers"]).values():
        _validate_container_resources(resources)


def load_profiles(path: str | os.PathLike[str]) -> list[Profile]:
    """Document the load profiles operation."""
    with Path(path).open() as source:
        profiles = json.load(source)
    if not isinstance(profiles, list):
        message = "Profiles must be a JSON list"
        raise ValueError(message)
    for profile in cast("list[dict[str, object]]", profiles):
        _validate_profile(profile)
    return cast("list[Profile]", profiles)


def matching_profile(pod: Pod, profiles: Sequence[Profile]) -> Profile | None:
    """Document the matching profile operation."""
    reference = owner(pod)
    matches = [
        profile
        for profile in profiles
        if reference
        and profile["namespace"] == pod["metadata"]["namespace"]
        and profile["ownerKind"] == reference["kind"]
        and re.fullmatch(profile["ownerPattern"], reference.get("name", ""))
    ]
    if len(matches) > 1:
        raise RuntimeError("Ambiguous resource profiles for " + label(pod))
    return matches[0] if matches else None


def _container_mismatches(
    kind: str, name: str, container: Container, expected: ResourceProfile
) -> list[str]:
    """Return resource mismatches between one live container and its profile."""
    mismatches = []
    resources = container.get("resources", {})
    for mode in RESOURCE_MODES:
        for resource, desired in expected[mode].items():
            actual = resources.get(mode, {}).get(resource)
            if not positive(actual) or quantity(actual) != quantity(desired):
                mismatches.append(kind + "/" + name + "/" + mode + "/" + resource)
    if expected.get("removeCpuLimit") and "cpu" in resources.get("limits", {}):
        mismatches.append(kind + "/" + name + "/limits/cpu-present")
    return mismatches


def profile_mismatches(pod: Pod, profile: Profile | None) -> list[str]:
    """Document the profile mismatches operation."""
    if profile is None:
        return []
    mismatches = []
    spec = pod.get("spec", {})
    for key, desired in profile.get("nodeSelector", {}).items():
        if spec.get("nodeSelector", {}).get(key) != desired:
            mismatches.append("nodeSelector/" + key)
    hostname = profile.get("nodeSelector", {}).get("kubernetes.io/hostname")
    if hostname and spec.get("nodeName") and spec["nodeName"] != hostname:
        mismatches.append("nodeName")
    present = set()
    for kind in CONTAINER_KINDS:
        for container in pod.get("spec", {}).get(kind, []):
            name = container["name"]
            present.add(name)
            if name not in profile["containers"]:
                mismatches.append(kind + "/" + name + "/missing-profile")
                continue
            mismatches.extend(
                _container_mismatches(kind, name, container, profile["containers"][name])
            )
    mismatches.extend(
        name + "/missing-container" for name in profile["containers"].keys() - present
    )
    return mismatches


def needs_reconcile(pod: Pod, profiles: Sequence[Profile] = ()) -> bool:
    """Document the needs reconcile operation."""
    return bool(deficits(pod) or profile_mismatches(pod, matching_profile(pod, profiles)))


def deficits(pod: Pod) -> list[str]:
    """Document the deficits operation."""
    missing: list[str] = []
    for kind in CONTAINER_KINDS:
        for container in pod.get("spec", {}).get(kind, []):
            resources = container.get("resources", {})
            for mode, required in (("requests", RESOURCE_NAMES), ("limits", LIMIT_RESOURCE_NAMES)):
                missing.extend(
                    kind + "/" + container["name"] + "/" + mode + "/" + resource
                    for resource in required
                    if not positive(resources.get(mode, {}).get(resource))
                )
    return missing


def active(pod: Pod) -> bool:
    """Document the active operation."""
    return pod.get("status", {}).get("phase") not in ("Succeeded", "Failed")


def owner(pod: Pod) -> OwnerReference | None:
    """Document the owner operation."""
    return next(
        (item for item in pod["metadata"].get("ownerReferences", []) if item.get("controller")),
        None,
    )


def supported(pod: Pod) -> bool:
    """Document the supported operation."""
    reference = owner(pod)
    return bool(
        reference
        and reference["kind"] in SUPPORTED_OWNERS
        and not pod["metadata"].get("annotations", {}).get("kubernetes.io/config.mirror")
    )


def ready(pod: Pod) -> bool:
    """Document the ready operation."""
    return (
        active(pod)
        and not pod["metadata"].get("deletionTimestamp")
        and any(
            item.get("type") == "Ready" and item.get("status") == "True"
            for item in pod.get("status", {}).get("conditions", [])
        )
    )


def same_workload(original: Pod, candidate: Pod) -> bool:
    """Document the same workload operation."""
    original_owner, candidate_owner = owner(original), owner(candidate)
    if not original_owner or not candidate_owner:
        return False
    if (
        original["metadata"]["namespace"] != candidate["metadata"]["namespace"]
        or original_owner["uid"] != candidate_owner["uid"]
    ):
        return False
    if original_owner["kind"] == "DaemonSet":
        return original.get("spec", {}).get("nodeName") == candidate.get("spec", {}).get("nodeName")
    if original_owner["kind"] == "StatefulSet":
        return original["metadata"]["name"] == candidate["metadata"]["name"]
    return True


def eviction_payload(pod: Pod) -> dict[str, object]:
    """Document the eviction payload operation."""
    metadata = pod["metadata"]
    return {
        "apiVersion": "policy/v1",
        "kind": "Eviction",
        "metadata": {"namespace": metadata["namespace"], "name": metadata["name"]},
        "deleteOptions": {"preconditions": {"uid": metadata["uid"]}},
    }


class Client:
    """Kubectl client for reading pod state under the reconcile policy."""

    def __init__(self, kubectl: str, kubeconfig: str) -> None:
        """Initialize the kubectl client."""
        self.command = [kubectl, "--kubeconfig", kubeconfig, "--request-timeout=30s"]

    def pods(self) -> list[Pod]:
        """Return the full PodList "items" across all namespaces."""
        result = subprocess.run(
            [*self.command, "get", "pods", "--all-namespaces", "-o", "json"],
            capture_output=True,
            text=True,
            check=True,
            timeout=40,
        )
        return cast("list[Pod]", json.loads(result.stdout)["items"])

    def evict(self, pod: Pod) -> subprocess.CompletedProcess[str]:
        """Evict the given pod manifest via the kubectl eviction API."""
        metadata = pod["metadata"]
        endpoint = (
            "/api/v1/namespaces/"
            + metadata["namespace"]
            + "/pods/"
            + metadata["name"]
            + "/eviction"
        )
        return subprocess.run(
            [*self.command, "create", "--raw", endpoint, "-f", "-"],
            input=json.dumps(eviction_payload(pod)),
            capture_output=True,
            text=True,
            timeout=40,
            check=False,
        )


def label(pod: Pod) -> str:
    """Document the label operation."""
    return pod["metadata"]["namespace"] + "/" + pod["metadata"]["name"]


def excluded(pod: Pod, nodes: Collection[str]) -> bool:
    """Document the excluded operation."""
    spec = pod.get("spec", {})
    return (
        spec.get("nodeName") in nodes
        or spec.get("nodeSelector", {}).get("kubernetes.io/hostname") in nodes
    )


def audit(
    pods: Collection[Pod], excluded_nodes: Collection[str] = (), profiles: Sequence[Profile] = ()
) -> list[Pod]:
    """Document the audit operation."""
    active_pods = [pod for pod in pods if active(pod)]
    coverage = [(pod, matching_profile(pod, profiles)) for pod in active_pods]
    deficient = [pod for pod in active_pods if needs_reconcile(pod, profiles)]
    if profiles:
        for pod, profile in coverage:
            if profile is None:
                print(
                    json.dumps({"pod": label(pod), "profile": "unmatched", "owner": owner(pod)}),
                    flush=True,
                )
    for pod in deficient:
        print(
            json.dumps(
                {
                    "pod": label(pod),
                    "uid": pod["metadata"]["uid"],
                    "owner": owner(pod),
                    "supported": supported(pod),
                    "excluded": excluded(pod, excluded_nodes),
                    "node": pod.get("spec", {}).get("nodeName"),
                    "missing_resources": deficits(pod),
                    "profile_mismatches": profile_mismatches(pod, matching_profile(pod, profiles)),
                }
            ),
            flush=True,
        )
    actionable = [pod for pod in deficient if not excluded(pod, excluded_nodes)]
    summary = {
        "active": sum(active(pod) for pod in pods),
        "deficient": len(deficient),
        "actionable_deficient": len(actionable),
        "excluded_deficient": len(deficient) - len(actionable),
        "excluded_nodes": sorted(excluded_nodes),
        "unsupported": sum(not supported(pod) for pod in actionable),
        "profiled_active": sum(profile is not None for _, profile in coverage),
        "unprofiled_active": sum(profile is None for _, profile in coverage),
    }
    print(json.dumps({"summary": summary}), flush=True)
    return actionable


def reconcile_one(
    client: Client, original: Pod, timeout: float, interval: float, profiles: Sequence[Profile] = ()
) -> None:
    """Document the reconcile one operation."""
    deadline = time.monotonic() + timeout
    before = client.pods()
    current = next(
        (pod for pod in before if pod["metadata"]["uid"] == original["metadata"]["uid"]), None
    )
    if current is None or not active(current) or not needs_reconcile(current, profiles):
        print("Already replaced or compliant: " + label(original), flush=True)
        return
    previous_uids = {pod["metadata"]["uid"] for pod in before if same_workload(original, pod)}
    print("Evicting: " + label(original), flush=True)
    while time.monotonic() < deadline:
        result = client.evict(original)
        if result.returncode == 0:
            break
        error = result.stderr + result.stdout
        if (
            "TooManyRequests" not in error
            and "429" not in error
            and "disruption budget" not in error.lower()
        ):
            raise RuntimeError("Eviction failed for " + label(original) + ": " + error.strip())
        print("Waiting for disruption budget: " + label(original), flush=True)
        time.sleep(interval)
    else:
        raise TimeoutError("Disruption budget timeout: " + label(original))
    while time.monotonic() < deadline:
        pods = client.pods()
        old_present = any(pod["metadata"]["uid"] == original["metadata"]["uid"] for pod in pods)
        replacements = [
            pod
            for pod in pods
            if same_workload(original, pod) and pod["metadata"]["uid"] not in previous_uids
        ]
        valid = [pod for pod in replacements if ready(pod) and not needs_reconcile(pod, profiles)]
        if not old_present and valid:
            print("Ready with desired resources: " + label(valid[0]), flush=True)
            return
        time.sleep(interval)
    raise TimeoutError(
        "Replacement did not become Ready with desired resources: " + label(original)
    )


def main() -> None:
    """Document the main operation."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--profiles")
    parser.add_argument("--exclude-node", action="append", default=[])
    parser.add_argument("--kubectl", default="kubectl")
    parser.add_argument("--kubeconfig", default="/etc/rancher/k3s/k3s.yaml")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--poll-interval", type=float, default=5)
    args = parser.parse_args()
    if args.timeout <= 0 or args.poll_interval <= 0:
        parser.error("Timeout and poll interval must be positive")
    os.environ.setdefault("K3S_CONFIG_FILE", "/dev/null")
    profiles = load_profiles(args.profiles) if args.profiles else []
    client = Client(args.kubectl, args.kubeconfig)
    deficient = audit(client.pods(), set(args.exclude_node), profiles)
    if not args.apply:
        return
    unsupported = [label(pod) for pod in deficient if not supported(pod)]
    if unsupported:
        raise RuntimeError(
            "Active deficient pods require manual owner handling before rollout: "
            + ", ".join(unsupported)
        )
    for pod in deficient:
        reconcile_one(client, pod, args.timeout, args.poll_interval, profiles)
    remaining = audit(client.pods(), set(args.exclude_node), profiles)
    if remaining:
        message = "Some active pods still lack required resources or differ from their profile"
        raise RuntimeError(message)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, TimeoutError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr, flush=True)
        sys.exit(1)
