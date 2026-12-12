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


def evaluate(payload: "dict[str, object]") -> "dict[str, object]":
    """Evaluate the relocation verdict for one rendered payload."""
    pods = cast("list[dict[str, object]]", payload.get("pods") or [])
    volumes = cast("list[dict[str, object]]", payload.get("volumes") or [])
    # A renamed claim template can coexist with the original local PV. Never
    # infer which contains authoritative history from pod absence or list order.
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
            return {"action": "refuse", "node": None, "claim": name}
    current = live_node(pods, volumes)
    action = decide(
        cast("str | None", payload.get("desired")), current, _relocate=bool(payload.get("relocate"))
    )
    return {"action": action, "node": current, "claim": claim_name(volumes)}


def main() -> int:
    """Execute the main operation."""
    json.dump(evaluate(json.load(sys.stdin)), sys.stdout)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
