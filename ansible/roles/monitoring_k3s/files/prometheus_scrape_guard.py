"""Check Prometheus scrape limits against pod resource requests."""

import json
import sys

MEMORY_FACTORS = (
    ("Ti", 1024**4),
    ("Gi", 1024**3),
    ("Mi", 1024**2),
    ("Ki", 1024),
    ("T", 1000**4),
    ("G", 1000**3),
    ("M", 1000**2),
    ("K", 1000),
    ("k", 1000),
)


def _mapping(target: object) -> "dict[str, object]":
    """Narrow one scrape document object or refuse the malformed input."""
    if not isinstance(target, dict):
        failure = "scrape document member must be a JSON object"
        raise TypeError(failure)
    return target


def _sequence(target: object) -> "list[object]":
    """Narrow one scrape document array or refuse the malformed input."""
    if not isinstance(target, list):
        failure = "scrape document member must be a JSON array"
        raise TypeError(failure)
    return target


def memory_bytes(value: object) -> int:
    """Convert one Kubernetes memory quantity into bytes."""
    text = str(value).strip()
    for suffix, factor in MEMORY_FACTORS:
        if text.endswith(suffix):
            return int(float(text[: -len(suffix)]) * factor)
    return int(float(text))


def _pod_problems(running: list[object]) -> list[str]:
    """Return per-Pod problems for effective Prometheus containers."""
    found = []
    for pod_object in running:
        pod = _mapping(pod_object)
        containers = [
            c
            for c in _sequence(_mapping(pod.get("spec") or {}).get("containers") or [])
            if _mapping(c)["name"] == "prometheus"
        ]
        statuses = [
            c
            for c in _sequence(_mapping(pod.get("status") or {}).get("containerStatuses") or [])
            if _mapping(c)["name"] == "prometheus"
        ]
        if len(containers) != 1 or len(statuses) != 1:
            found.append("Prometheus Pod container/status is missing or ambiguous")
            continue
        if not _mapping(statuses[0]).get("ready"):
            found.append("Prometheus container is not Ready")
        for label, resource_raw in (
            ("Pod spec", _mapping(containers[0]).get("resources") or {}),
            ("runtime status", _mapping(statuses[0]).get("resources") or {}),
        ):
            limits = _mapping(_mapping(resource_raw).get("limits") or {})
            if memory_bytes(limits.get("memory", "0")) < memory_bytes("8Gi"):
                found.append("Effective Prometheus " + label + " memory limit is below 8Gi")
    return found


def problems(document: object, pods: object | None = None) -> list[str]:
    """Collect every scrape contract violation found in one deployment document."""
    if not document:
        return ["Prometheus is not installed"]
    document_map = _mapping(document)
    items = _sequence(document_map["items"]) if "items" in document_map else [document_map]
    if not items:
        return ["Prometheus is not installed"]
    spec = _mapping(_mapping(items[0]).get("spec") or {})
    found = []
    if spec.get("scrapeInterval") != "5s":
        found.append("Prometheus scrapeInterval is not 5s")
    resources = _mapping(spec.get("resources") or {})
    limits = _mapping(resources.get("limits") or {})
    limit = limits.get("memory", "0")
    if memory_bytes(limit) < memory_bytes("8Gi"):
        found.append("Prometheus memory limit is below 8Gi")
    if pods is not None:
        running = [
            p_object
            for p_object in _sequence(_mapping(pods).get("items", []))
            if _mapping(_mapping(p_object).get("status") or {}).get("phase") == "Running"
        ]
        if not running:
            found.append("No running Prometheus Pod to verify effective memory")
        found.extend(_pod_problems(running))
    return found


def main() -> int:
    """Execute the main operation."""
    document = json.load(sys.stdin)
    found = (
        problems(document["prometheus"], document["pods"])
        if "prometheus" in document and "pods" in document
        else problems(document)
    )
    if found:
        print("; ".join(found), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
