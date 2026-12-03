"""Check that cluster resource requests stay within the configured budget."""

import argparse
import copy
import json
import re
import sys
from collections.abc import Iterator, Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Protocol, TypedDict, cast

RESOURCES: tuple[str, ...] = ("cpu", "memory", "ephemeral-storage")
QUANTITY = re.compile(r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+))([eE][+-]?\d+|[numkKMGTPE]|[KMGTPE]i)?$")

# A Kubernetes resource quantity normalised into base units.
type Quantity = Decimal
# One quantity per tracked resource name.
type Vector = dict[str, Quantity]
# The object graph loaded from the reviewed inventory and profile documents.
type Json = dict[str, object]
# A Kubernetes collection document.
type JsonList = list[object]
# A JSON document or collection read from an inventory file.
type JsonView = Json | JsonList | ListWrapper | Iterable
# The same two shapes as sequences, so read-only iteration stays sound.
type JsonSeq = Sequence[Json] | Sequence[JsonList]
# Owner matcher for one budget profile, compiled only once proven textual.
type Pattern = re.Pattern[str]


class ListWrapper(Protocol):
    """A Kubernetes List document: this module only ever reads its items."""

    def __getitem__(self, key: str) -> object:
        """Return the value stored under one document key."""
        ...


class Iterable(Protocol):
    """Any iterable, so a raw collection keeps its own identity when read back."""

    def __iter__(self) -> Iterator[object]:
        """Yield each entry of the collection."""
        ...


# Per-container budget contracts, keyed by container name.
type ProfileContainers = dict[str, Json]


# Budget scope disclaimer, reported verbatim: this is a current-placement view,
# not a scheduler simulation, and requests are not actual usage.
SCOPE_NOTE = (
    "Current placement only; not a scheduler simulation or an N-1, rollout, "
    "peak-use or memory-safety guarantee."
    " Requests are not actual usage. Unassigned pods are not charged to any node."
)

# Reported unit for each tracked resource.
UNITS: dict[str, str] = {
    "cpu": "cores",
    "memory": "bytes",
    "ephemeral-storage": "bytes",
}


class NodeEntry(TypedDict):
    """One node's allocatable capacity and the requests charged against it.

    The remaining-capacity keys are computed once per report and are therefore
    absent until ``_flag_overcommit`` has run.
    """

    allocatable: Vector
    current_requests: Vector
    proposed_requests: Vector
    pods: int
    current_remaining: Vector
    proposed_remaining: Vector


class Unassigned(TypedDict):
    """A pod without a node: reported, but charged to no node."""

    pod: str
    current_requests: Vector
    proposed_requests: Vector


class Report(TypedDict):
    """The complete budget verdict for one read-only comparison."""

    scope: str
    nodes: dict[str, NodeEntry]
    unassigned: list[Unassigned]
    errors: list[str]
    ok: bool
    units: dict[str, str]


def quantity(value: object) -> Quantity:
    """Convert one Kubernetes quantity spelling into base units.

    Accepts decimal SI and binary suffixes; rejects anything the reviewed
    grammar does not recognise, including negative values.
    """
    match = QUANTITY.fullmatch(str(value))
    if not match:
        msg = "Invalid resource quantity: " + str(value)
        raise ValueError(msg)
    number = Decimal(match[1])
    suffix = match[2] or ""
    if suffix.startswith(("e", "E")) and len(suffix) > 1 and not suffix.endswith("i"):
        result = number * Decimal(10) ** int(suffix[1:])
    elif suffix.endswith("i"):
        result = number * Decimal(1024) ** ("KMGTPE".index(suffix[0]) + 1)
    else:
        result = (
            number
            * Decimal(10)
            ** {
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
            }[suffix]
        )
    if result < 0:
        msg = "Negative resource quantity: " + str(value)
        raise ValueError(msg)
    return result


def vector(values: Mapping[str, object] | None = None) -> Vector:
    """Read the tracked resources from a request map, defaulting to zero."""
    return {name: quantity((values or {}).get(name, 0)) for name in RESOURCES}


def add(left: Vector, right: Vector) -> Vector:
    """Sum two request vectors resource by resource."""
    return {name: left[name] + right[name] for name in RESOURCES}


def maximum(left: Vector, right: Vector) -> Vector:
    """Take the per-resource maximum of two request vectors."""
    return {name: max(left[name], right[name]) for name in RESOURCES}


def effective_requests(pod: Json) -> Vector:
    """Charge sidecar peaks and pod-level overrides into one request vector."""
    spec = cast("Json", pod.get("spec", {}))
    total, sidecars, init_peak = vector(), vector(), vector()
    for entry in cast("list[Json]", spec.get("containers", [])):
        resources = cast("Json", entry.get("resources", {}))
        total = add(total, vector(cast("Json", resources.get("requests"))))
    for entry in cast("list[Json]", spec.get("initContainers", [])):
        resources = cast("Json", entry.get("resources", {}))
        requested = vector(cast("Json", resources.get("requests")))
        if entry.get("restartPolicy") == "Always":
            sidecars = add(sidecars, requested)
            init_peak = maximum(init_peak, sidecars)
        else:
            init_peak = maximum(init_peak, add(sidecars, requested))
    total = maximum(add(total, sidecars), init_peak)
    pod_resources = cast("Json", spec.get("resources", {}))
    for name, value in cast("Json", pod_resources.get("requests", {})).items():
        if name in RESOURCES:
            total[name] = quantity(value)
    return add(total, vector(cast("Json", spec.get("overhead"))))


def proposed_pod(pod: Json, profiles: JsonView | JsonSeq) -> Json:
    """Apply the single matching budget profile to a deep copy of the pod."""
    metadata = cast("Json", pod["metadata"])
    namespace = cast("str", metadata.get("namespace", "default"))
    label = namespace + "/" + cast("str", metadata["name"])
    owners = cast("list[Json]", metadata.get("ownerReferences", []))
    owner = next((candidate for candidate in owners if candidate.get("controller")), {})
    ordered = [cast("Json", entry) for entry in items(profiles)]
    matches = [
        profile
        for profile in ordered
        if profile["namespace"] == namespace
        and profile["ownerKind"] == owner.get("kind")
        and re.fullmatch(
            owner_pattern(profile),
            cast("str", owner.get("name", "")),
        )
    ]
    if len(matches) != 1:
        reason = "ambiguous profiles" if matches else "unmatched profile"
        msg = label + ": " + reason
        raise ValueError(msg)
    expected = cast("ProfileContainers", matches[0]["containers"])
    result = copy.deepcopy(pod)
    spec = cast("Json", result["spec"])
    present: set[str] = set()
    for field in ("containers", "initContainers"):
        for entry in cast("list[Json]", spec.get(field, [])):
            name = cast("str", entry["name"])
            present.add(name)
            if name not in expected:
                msg = label + "/" + name + ": unmatched container"
                raise ValueError(msg)
            resources = cast("Json", entry.setdefault("resources", {}))
            for mode in ("requests", "limits"):
                cast("Json", resources.setdefault(mode, {})).update(
                    cast("Json", expected[name].get(mode, {}))
                )
            if expected[name].get("removeCpuLimit"):
                cast("Json", resources["limits"]).pop("cpu", None)
    if set(expected) - present:
        msg = (
            label
            + ": profile contains absent containers "
            + ", ".join(sorted(set(expected) - present))
        )
        raise ValueError(msg)
    return result


def items(value: JsonView | JsonSeq) -> JsonList:
    """Read a Kubernetes collection, unwrapping a List wrapper if present.

    A raw collection is handed back unchanged, exactly as before: this module
    only ever iterates the result.
    """
    if isinstance(value, dict):
        return cast("JsonList", value["items"])
    return cast("JsonList", value)


def _validate_container(resources: Json) -> None:
    """Require positive requests, ordered limits and boolean CPU-limit removal."""
    requests = cast("Json", resources.get("requests", {}))
    for name in RESOURCES:
        if name not in requests or quantity(requests[name]) <= 0:
            msg = "Profile requires positive requests/" + name
            raise ValueError(msg)
    for name, limit in cast("Json", resources.get("limits", {})).items():
        if name in RESOURCES and quantity(limit) < quantity(requests[name]):
            msg = "Profile limit below request: " + name
            raise ValueError(msg)
    remove = resources.get("removeCpuLimit", False)
    if not isinstance(remove, bool):
        msg = "removeCpuLimit must be boolean"
        raise TypeError(msg)
    limits = cast("Json", resources.get("limits", {}))
    if remove and "cpu" in limits:
        msg = "Profile cannot set and remove CPU limit"
        raise ValueError(msg)


def owner_pattern(profile: Json) -> Pattern:
    """Compile a profile owner pattern once it is proven a non-empty string."""
    raw = profile.get("ownerPattern")
    if not isinstance(raw, str) or not raw:
        msg = "Profile requires ownerPattern"
        raise TypeError(msg)
    return re.compile(raw)


def _validate_profile(profile: Json) -> None:
    """Check one budget profile's identifying fields and container contracts."""
    for name in ("namespace", "ownerKind", "ownerPattern"):
        if not isinstance(profile.get(name), str) or not profile[name]:
            msg = "Profile requires " + name
            raise ValueError(msg)
    # Compiling proves the reviewed owner pattern is actually usable.
    owner_pattern(profile)
    containers = profile.get("containers")
    if not isinstance(containers, dict) or not containers:
        msg = "Profile requires containers"
        raise ValueError(msg)
    for resources in containers.values():
        _validate_container(resources)


def validate_profiles(profiles: JsonView | JsonSeq) -> None:
    """Validate the shape and content of every budget profile."""
    if not isinstance(profiles, list):
        msg = "Profiles must be a JSON list"
        raise TypeError(msg)
    for entry in profiles:
        _validate_profile(cast("Json", entry))


def _node_table(nodes: JsonView | JsonSeq) -> dict[str, NodeEntry]:
    """Summarize each node's allocatable capacity keyed by its name."""
    table: dict[str, NodeEntry] = {}
    for raw_node in items(nodes):
        node = cast("Json", raw_node)
        name = cast("str", cast("Json", node["metadata"])["name"])
        status = cast("Json", node["status"])
        table[name] = {
            "allocatable": vector(cast("Json", status["allocatable"])),
            "current_requests": vector(),
            "proposed_requests": vector(),
            "pods": 0,
            "current_remaining": {},
            "proposed_remaining": {},
        }
    return table


def _flag_overcommit(nodes: dict[str, NodeEntry], errors: list[str]) -> None:
    """Compute remaining capacity per node and record every deficit."""
    for name, node in nodes.items():
        allocatable = node["allocatable"]
        current = node["current_requests"]
        proposed = node["proposed_requests"]
        node["current_remaining"] = {
            resource: allocatable[resource] - current[resource] for resource in RESOURCES
        }
        node["proposed_remaining"] = {
            resource: allocatable[resource] - proposed[resource] for resource in RESOURCES
        }
        for resource, remaining in node["proposed_remaining"].items():
            if remaining < 0:
                errors.append(name + ": proposed requests exceed allocatable " + resource)


def budget(
    pods: JsonView | JsonSeq,
    nodes: JsonView | JsonSeq,
    profiles: JsonView | JsonSeq,
) -> Report:
    """Compare current against profile-proposed requests for every placed pod."""
    validate_profiles(profiles)
    report: Report = {
        "scope": SCOPE_NOTE,
        "nodes": _node_table(nodes),
        "unassigned": [],
        "errors": [],
        "ok": False,
        "units": dict(UNITS),
    }
    for raw_pod in items(pods):
        pod = cast("Json", raw_pod)
        status = cast("Json", pod.get("status", {}))
        if status.get("phase") in ("Succeeded", "Failed"):
            continue
        metadata = cast("Json", pod["metadata"])
        namespace = cast("str", metadata.get("namespace", "default"))
        label = namespace + "/" + cast("str", metadata["name"])
        try:
            proposed = proposed_pod(pod, profiles)
        except ValueError as error:
            report["errors"].append(str(error))
            proposed = pod
        current, future = effective_requests(pod), effective_requests(proposed)
        spec = cast("Json", pod.get("spec", {}))
        node_name = cast("str", spec.get("nodeName", ""))
        if not node_name:
            report["unassigned"].append(
                {"pod": label, "current_requests": current, "proposed_requests": future}
            )
            continue
        if node_name not in report["nodes"]:
            report["errors"].append(label + ": unknown node " + node_name)
            continue
        entry = report["nodes"][node_name]
        entry["pods"] += 1
        entry["current_requests"] = add(entry["current_requests"], current)
        entry["proposed_requests"] = add(entry["proposed_requests"], future)
    _flag_overcommit(report["nodes"], report["errors"])
    report["ok"] = not report["errors"]
    report["units"] = dict(UNITS)
    return report


def main() -> int:
    """Load three reviewed JSON documents and print the budget verdict."""
    parser = argparse.ArgumentParser(
        description="Read-only current-placement request budget comparison"
    )
    for name in ("pods", "nodes", "profiles"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    try:
        documents: list[Json | JsonList] = []
        for path in (args.pods, args.nodes, args.profiles):
            with Path(path).open(encoding="utf-8") as source:
                documents.append(json.load(source))
        pods, nodes, profiles = documents
        report = budget(pods, nodes, cast("list[Json]", profiles))
        print(
            json.dumps(
                report,
                indent=2,
                default=lambda value: str(value) if isinstance(value, Decimal) else value,
            )
        )
        return 0 if report["ok"] else 1
    except (ValueError, KeyError, TypeError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
