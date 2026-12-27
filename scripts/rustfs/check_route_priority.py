"""Offline comparison of saved Kubernetes Ingress JSON; never contacts a cluster.

Usage: python scripts/rustfs/check_route_priority.py desired.json observed.json
Inputs are an Ingress or a Kubernetes List of Ingress objects. This checks only
priority parity for desired routes, not ownership, reachability or rollout.
"""

import json
import sys
from pathlib import Path

ANNOTATION = "traefik.ingress.kubernetes.io/router.priority"


def priorities(document: object) -> dict[tuple[str, str], int]:
    """Index explicit priorities, rejecting incomplete or ambiguous snapshots."""
    if not isinstance(document, dict):
        message = "snapshot must be an object"
        raise TypeError(message)
    items = document.get("items") if document.get("kind") == "List" else [document]
    if not isinstance(items, list) or not items:
        message = "empty or invalid ingress snapshot"
        raise ValueError(message)
    result = {}
    for item in items:
        if not isinstance(item, dict) or item.get("kind") != "Ingress":
            message = "snapshot must contain only Ingress objects"
            raise ValueError(message)
        metadata = item["metadata"]
        key = (metadata.get("namespace", "default"), metadata["name"])
        value = metadata.get("annotations", {}).get(ANNOTATION)
        if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
            message = "explicit decimal priority required"
            raise ValueError(message)
        if key in result:
            message = "duplicate ingress identity"
            raise ValueError(message)
        result[key] = int(value)
    return result


def check(desired: object, observed: object) -> list[str]:
    """Return bounded identity-only diagnostics; extra routes block acceptance."""
    expected, actual = priorities(desired), priorities(observed)
    return [
        f"{namespace}/{name}: priority mismatch or missing route"
        for namespace, name in sorted(expected.keys() | actual.keys())
        if expected.get((namespace, name)) != actual.get((namespace, name))
    ]


SNAPSHOT_ARGC = 3


def main() -> int:
    """Read local files only and fail closed on malformed input."""
    if len(sys.argv) != SNAPSHOT_ARGC:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        errors = check(*(json.loads(Path(path).read_text()) for path in sys.argv[1:]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        print("Invalid local ingress snapshot", file=sys.stderr)
        return 2
    print("\n".join(errors) if errors else "Priority parity accepted (offline only)")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
