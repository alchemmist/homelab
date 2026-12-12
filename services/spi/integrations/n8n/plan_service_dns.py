"""Read a live workflow and Service projection on stdin; emit only a DNS change plan."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import cast

from service_endpoint import CONTRACT, PATHS, validate_service, validate_workflow

WORKFLOW_ID = "J9akzlydrf9XZiID"
TEMPLATE = Path(__file__).with_name("triage-workflow.json")


def plan(live: dict[str, object], service: dict[str, object]) -> dict[str, object]:
    """Reject unreviewed stages, unpublished edits and mixed transport states."""
    desired = cast("dict[str, object]", json.loads(TEMPLATE.read_text()))
    contract = cast("dict[str, object]", json.loads(CONTRACT.read_text()))
    base = validate_service(service, contract)
    validate_workflow(desired, base)
    if not (
        live.get("id") == WORKFLOW_ID
        and live.get("name") == desired["name"]
        and live.get("active") is True
        and live.get("versionId")
        and live.get("versionId") == live.get("activeVersionId")
    ):
        msg = "WORKFLOW_IDENTITY_OR_VERSION_DRIFT"
        raise ValueError(msg)
    legacy = f"http://{contract['cluster_ip']}:{contract['port']}"
    desired_nodes = cast("list[dict[str, object]]", desired["nodes"])
    targets = {n["name"]: n for n in desired_nodes if n["name"] in PATHS}
    seen: set[object] = set()
    changes: list[dict[str, object]] = []
    for node_item in cast("list[dict[str, object]]", live["nodes"]):
        node = node_item
        name = node["name"]
        if name not in targets:
            if node["type"] == "n8n-nodes-base.httpRequest":
                msg = "UNEXPECTED_HTTP_STAGE"
                raise ValueError(msg)
            continue
        target = targets[name]
        params = cast("dict[str, object]", node["parameters"])
        target_params = cast("dict[str, object]", target["parameters"])
        if (
            name in seen
            or node["id"] != target["id"]
            or node["type"] != target["type"]
            or params.get("method") != "POST"
            or node.get("retryOnFail", False)
        ):
            msg = "STAGE_IDENTITY_OR_POLICY_DRIFT"
            raise ValueError(msg)
        seen.add(name)
        before = params.get("url")
        after = target_params["url"]
        if before == after:
            continue
        if before != legacy + "/" + PATHS[name]:
            msg = "UNEXPECTED_STAGE_URL"
            raise ValueError(msg)
        changes.append({"nodeId": node["id"], "from": before, "to": after})
    if seen != set(PATHS) or len(changes) not in (0, len(PATHS)):
        msg = "INCOMPLETE_OR_MIXED_STAGES"
        raise ValueError(msg)
    return {
        "workflowId": WORKFLOW_ID,
        "expectedVersionId": live["versionId"],
        "changes": changes,
    }


if __name__ == "__main__":
    payload = cast("dict[str, dict[str, object]]", json.load(sys.stdin))
