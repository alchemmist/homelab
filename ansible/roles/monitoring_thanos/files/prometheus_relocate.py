"""Check that the Prometheus data volume claim matches the live pod's node."""

import json
import re
import sys
from typing import cast

CLAIM_PREFIX = "prometheus-kube-prometheus-stack-prometheus-db"
POD_PREFIX = "prometheus-kube-prometheus-stack-prometheus-"


def live_node(pods: "list[dict[str, object]]", volumes: "list[dict[str, object]]") -> "str | None":
    """Return the node currently holding the live Prometheus data volume."""
    for pod in pods:
        meta = cast("dict[str, object]", pod.get("metadata", {}))
        name = cast("str", meta.get("name", ""))
        if not name.startswith(POD_PREFIX):
            continue
        node = cast("dict[str, object]", pod.get("spec", {})).get("nodeName")
        if node:
            return cast("str", node)
    for volume in volumes:
        spec = cast("dict[str, object]", volume.get("spec", {}))
        claim = cast("dict[str, object]", spec.get("claimRef") or {})
        if not str(claim.get("name", "")).startswith(CLAIM_PREFIX):
            continue
        affinity = cast("dict[str, object]", spec.get("nodeAffinity", {}))
        required = cast("dict[str, object]", affinity.get("required", {}))
        terms = cast("list[dict[str, object]]", required.get("nodeSelectorTerms", []))
        for term in terms:
            expressions = cast("list[dict[str, object]]", term.get("matchExpressions", []))
            for expression in expressions:
                if expression.get("key") == "kubernetes.io/hostname" and expression.get("values"):
                    return cast("list[str]", expression["values"])[0]
    return None


def claim_name(volumes: "list[dict[str, object]]") -> "str | None":
    """Return the Prometheus data volume claim name, if present."""
    for volume in volumes:
        spec = cast("dict[str, object]", volume.get("spec", {}))
        claim = cast("dict[str, object]", spec.get("claimRef") or {})
        name = str(claim.get("name", ""))
        if name.startswith(CLAIM_PREFIX):
            return name
    return None


def decide(desired_node: "str | None", current_node: "str | None", *, _relocate: bool) -> str:
    """Refuse relocation unless the live claim already matches the desired node.

    Relocation approval is a separate human gate, not a signal
    here.
    """
    del _relocate
    if current_node in (None, "", desired_node):
        return "proceed"
    return "refuse"


def _object(value: object) -> dict[str, object]:
    """Reject malformed Kubernetes fields instead of interpreting them as empty."""
    if not isinstance(value, dict):
        message = "expected a Kubernetes object"
        raise TypeError(message)
    return value


def _rows(value: object) -> list[dict[str, object]]:
    """Validate array entries before using them as claim or readiness evidence."""
    if not isinstance(value, list):
        message = "expected a Kubernetes array"
        raise TypeError(message)
    return [_object(row) for row in value]


def evaluate(payload: "dict[str, object]") -> "dict[str, object]":
    """Evaluate placement without inferring claim authority from list order or absence.

    A retained legacy volume may coexist with a renamed claim. The reviewed
    template, bound volume affinity and actual Ready consumer must agree.
    """
    pods = cast("list[dict[str, object]]", payload.get("pods") or [])
    volumes = cast("list[dict[str, object]]", payload.get("volumes") or [])
    namespace = payload.get("namespace", "cattle-monitoring-system")
    for volume in volumes:
        spec = cast("dict[str, object]", volume.get("spec", {}))
        claim = cast("dict[str, object]", spec.get("claimRef") or {})
        name = str(claim.get("name", ""))
        if claim.get("namespace", namespace) != namespace:
            continue
        if re.fullmatch(r".+-" + re.escape(POD_PREFIX) + r"[0-9]+", name) and not re.fullmatch(
            re.escape(CLAIM_PREFIX + "-" + POD_PREFIX) + r"[0-9]+", name
        ):
            desired = payload.get("desired")
            expected = f"{payload.get('template')}-{POD_PREFIX}0"
            terms = _object(_object(spec.get("nodeAffinity", {})).get("required", {})).get(
                "nodeSelectorTerms", []
            )
            pinned = [
                {
                    "matchExpressions": [
                        {
                            "key": "kubernetes.io/hostname",
                            "operator": "In",
                            "values": [desired],
                        }
                    ]
                }
            ]
            if (
                name == expected
                and claim.get("namespace") == namespace
                and _object(volume.get("status", {})).get("phase") == "Bound"
                and terms == pinned
                and len(pods) == 1
                and desired
            ):
                pod = pods[0]
                meta = _object(pod.get("metadata", {}))
                ps = _object(pod.get("spec", {}))
                if (
                    meta.get("name") == POD_PREFIX + "0"
                    and meta.get("namespace") == namespace
                    and not meta.get("deletionTimestamp")
                    and ps.get("nodeName") == desired
                    and any(
                        _object(v.get("persistentVolumeClaim", {})).get("claimName") == name
                        for v in _rows(ps.get("volumes", []))
                    )
                    and any(
                        c.get("type") == "Ready" and c.get("status") == "True"
                        for c in _rows(_object(pod.get("status", {})).get("conditions", []))
                    )
                    and not any(
                        v is not volume
                        and re.fullmatch(r".+-" + re.escape(POD_PREFIX) + r"[0-9]+", n)
                        and n != CLAIM_PREFIX + "-" + POD_PREFIX + "0"
                        for v in volumes
                        for ref in [_object(_object(v.get("spec", {})).get("claimRef") or {})]
                        for n in [str(ref.get("name", ""))]
                        if ref.get("namespace") == namespace
                    )
                ):
                    return {"action": "proceed", "node": desired, "claim": name}
            return {"action": "refuse", "node": None, "claim": name}
    if payload.get("template") not in (None, CLAIM_PREFIX):
        return {"action": "refuse", "node": None, "claim": None}
    current = live_node(pods, volumes)
    action = decide(
        cast("str | None", payload.get("desired")),
        current,
        _relocate=bool(payload.get("relocate")),
    )
    return {"action": action, "node": current, "claim": claim_name(volumes)}


def main() -> int:
    """Execute the main operation."""
    json.dump(evaluate(json.load(sys.stdin)), sys.stdout)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
