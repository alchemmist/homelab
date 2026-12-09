"""Offline pre-handoff gate for explicitly supplied parent/child Argo evidence.

Read JSON {"parent": Application, "children": [Application, ...]} from stdin.
This verifies supplied evidence, not freshness, manual-sync fencing or authorization.
No cluster access or changes are performed.
"""

import json
import sys
from pathlib import Path
from typing import cast

import yaml

MISSING_EVIDENCE = "missing reconciliation evidence"
MISSING_CHILD_EVIDENCE = "missing child evidence"
WRONG_PARENT = "wrong parent Application"
MISSING_APPLICATION_EVIDENCE = "missing Application evidence"
UNRELATED_CHILDREN = "incomplete or unrelated child Applications"
MISSING_APPLICATION_IDENTITY = "missing Application identity"
DUPLICATE_APPLICATION_EVIDENCE = "duplicate Application evidence"
MISSING_OBSERVATION_IDENTITY = "missing observation identity"
PARENT_POLICY_DRIFT = "parent must remain reconciled with its tracked policy"
AUTOMATION_NOT_DISABLED = "automatic reconciliation is not explicitly disabled"
QUEUED_OPERATION = "queued operation"
IN_FLIGHT_OPERATION = "missing or in-flight operation state"


def require(condition: object, message: str) -> None:
    """Fail closed with a ValueError carrying the reviewed refusal message."""
    if not condition:
        raise ValueError(message)


def committed(path: Path) -> object:
    """Read one committed Argo Application manifest."""
    return yaml.safe_load(path.read_text())


def identity(app: object) -> tuple[object, object]:
    """Read the (namespace, name) identity from an Application's metadata."""
    meta = cast("dict[str, object]", cast("dict[str, object]", app).get("metadata", {}))
    return (meta.get("namespace"), meta.get("name"))


def expected_identities(
    root: Path,
) -> tuple[tuple[object, object], set[tuple[object, object]]]:
    """Collect the committed parent and child identities, never caller names."""
    parent = committed(root / "root.yaml")
    committed_children = {
        identity(committed(root / "apps" / f"{name}.yaml"))
        for name in ("traefik-moscow", "vpn-transit")
    }
    return identity(parent), committed_children


def check_operation_state(app: "dict[str, object]") -> None:
    """Refuse queued, running or ambiguous operations in the evidence."""
    require(app.get("operation") is None, QUEUED_OPERATION)
    app_status = cast("dict[str, object]", app.get("status", {}))
    app_sync = cast("dict[str, object]", app_status.get("sync", {}))
    state = app_status.get("operationState")
    if state is None and app_sync.get("status") == "Synced":
        return
    if (
        not isinstance(state, dict)
        or state.get("phase")
        not in {
            "Succeeded",
            "Failed",
            "Error",
        }
        or not state.get("finishedAt")
    ):
        raise ValueError(IN_FLIGHT_OPERATION)


def check_application(
    app: object,
    expected_parent: tuple[object, object],
    parent_automated: object,
    identities: "set[tuple[object, object]]",
) -> None:
    """Validate one supplied Application against the committed scope."""
    require(
        isinstance(app, dict) and app.get("kind") == "Application", MISSING_APPLICATION_EVIDENCE
    )
    record = cast("dict[str, object]", app)
    meta = cast("dict[str, object]", record.get("metadata", {}))
    observed = (meta.get("namespace"), meta.get("name"))
    require(
        all(isinstance(value, str) and value for value in observed),
        MISSING_APPLICATION_IDENTITY,
    )
    if observed in identities:
        raise ValueError(DUPLICATE_APPLICATION_EVIDENCE)
    identities.add(observed)
    require(
        bool(meta.get("uid")) and bool(meta.get("resourceVersion")), MISSING_OBSERVATION_IDENTITY
    )
    app_spec = cast("dict[str, object]", record.get("spec", {}))
    sync_policy = cast("dict[str, object]", app_spec.get("syncPolicy", {}))
    automated = sync_policy.get("automated", {})
    app_status = cast("dict[str, object]", record.get("status", {}))
    app_sync = cast("dict[str, object]", app_status.get("sync", {}))
    if observed == expected_parent:
        require(
            automated == parent_automated and app_sync.get("status") == "Synced",
            PARENT_POLICY_DRIFT,
        )
    else:
        require(
            isinstance(automated, dict)
            and cast("dict[str, object]", automated).get("enabled") is False,
            AUTOMATION_NOT_DISABLED,
        )
    check_operation_state(record)


def verify(evidence: object) -> None:
    """Reject incomplete evidence and queued, running or ambiguous operations.

    Identities are resolved from the committed owners, never from
    caller-selected names.
    """
    require(isinstance(evidence, dict), MISSING_EVIDENCE)
    records = cast("dict[str, object]", evidence)
    children = records.get("children")
    require(isinstance(children, list) and bool(children), MISSING_CHILD_EVIDENCE)
    root = Path(__file__).resolve().parents[2] / "deploy/argocd"
    expected_parent, expected_children = expected_identities(root)
    parent_committed = cast("dict[str, object]", committed(root / "root.yaml"))
    parent_spec = cast("dict[str, object]", parent_committed["spec"])
    parent_policy = cast("dict[str, object]", parent_spec["syncPolicy"])
    parent_automated = parent_policy["automated"]
    require(
        isinstance(records.get("parent"), dict) and identity(records["parent"]) == expected_parent,
        WRONG_PARENT,
    )
    child_list = cast("list[object]", children)
    require(
        all(isinstance(app, dict) for app in child_list),
        MISSING_APPLICATION_EVIDENCE,
    )
    if {identity(app) for app in child_list} != expected_children:
        raise ValueError(UNRELATED_CHILDREN)
    identities: set[tuple[object, object]] = set()
    for app in [records.get("parent"), *child_list]:
        check_application(app, expected_parent, parent_automated, identities)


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
