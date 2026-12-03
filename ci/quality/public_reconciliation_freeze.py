"""Offline pre-handoff gate for explicitly supplied parent/child Argo evidence.

Read JSON {"parent": Application, "children": [Application, ...]} from stdin.
This verifies supplied evidence, not freshness, manual-sync fencing or authorization.
No cluster access or changes are performed.
"""

import json
import sys
from pathlib import Path

import yaml


def verify(evidence: object) -> None:
    """Reject incomplete evidence and queued, running or ambiguous operations."""
    if not isinstance(evidence, dict):
        raise ValueError("missing reconciliation evidence")
    children = evidence.get("children")
    if not isinstance(children, list) or not children:
        raise ValueError("missing child evidence")
    # Resolve identities from the committed owners, never from caller-selected names.
    root = Path(__file__).resolve().parents[2] / "deploy/argocd"
    def identity(app):
        meta = app.get("metadata", {})
        return (meta.get("namespace"), meta.get("name"))

    def committed(path):
        return yaml.safe_load(path.read_text())

    parent = committed(root / "root.yaml")
    expected_parent = identity(parent)
    expected_children = {
        identity(committed(root / "apps" / f"{name}.yaml"))
        for name in ("traefik-moscow", "vpn-transit")
    }
    if not isinstance(evidence.get("parent"), dict) or identity(evidence["parent"]) != expected_parent:
        raise ValueError("wrong parent Application")
    if any(not isinstance(app, dict) for app in children):
        raise ValueError("missing Application evidence")
    if {identity(app) for app in children} != expected_children:
        raise ValueError("incomplete or unrelated child Applications")
    identities = set()
    for app in [evidence.get("parent"), *children]:
        if not isinstance(app, dict) or app.get("kind") != "Application":
            raise ValueError("missing Application evidence")
        meta = app.get("metadata", {})
        identity = (meta.get("namespace"), meta.get("name"))
        if not all(isinstance(value, str) and value for value in identity):
            raise ValueError("missing Application identity")
        if identity in identities:
            raise ValueError("duplicate Application evidence")
        identities.add(identity)
        if not meta.get("uid") or not meta.get("resourceVersion"):
            raise ValueError("missing observation identity")
        automated = app.get("spec", {}).get("syncPolicy", {}).get("automated", {})
        if identity == expected_parent:
            if automated != parent["spec"]["syncPolicy"]["automated"] or app.get("status", {}).get("sync", {}).get("status") != "Synced":
                raise ValueError("parent must remain reconciled with its tracked policy")
        elif not isinstance(automated, dict) or automated.get("enabled") is not False:
            raise ValueError("automatic reconciliation is not explicitly disabled")
        if app.get("operation") is not None:
            raise ValueError("queued operation")
        state = app.get("status", {}).get("operationState")
        if state is None and app.get("status", {}).get("sync", {}).get("status") == "Synced":
            continue
        if not isinstance(state, dict) or state.get("phase") not in {
            "Succeeded", "Failed", "Error"
        } or not state.get("finishedAt"):
            raise ValueError("missing or in-flight operation state")


def main() -> int:
    """Return a fail-closed exit status for local evidence."""
    try:
        verify(json.load(sys.stdin))
    except (ValueError, TypeError, AttributeError):
        print("reconciliation freeze evidence rejected", file=sys.stderr)
        return 1
    print("supplied parent/child freeze evidence verified; not handoff authorization")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
