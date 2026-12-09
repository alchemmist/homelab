"""Read a live workflow and Service projection on stdin; emit only a DNS change plan."""

import json
import sys
from pathlib import Path

from service_endpoint import CONTRACT, PATHS, validate_service, validate_workflow

WORKFLOW_ID = "J9akzlydrf9XZiID"
TEMPLATE = Path(__file__).with_name("triage-workflow.json")


def plan(live, service):
    """Reject unreviewed stages, unpublished edits and mixed transport states."""
    desired = json.loads(TEMPLATE.read_text())
    contract = json.loads(CONTRACT.read_text())
    base = validate_service(service, contract)
    validate_workflow(desired, base)
    if not (
        live.get("id") == WORKFLOW_ID
        and live.get("name") == desired["name"]
        and live.get("active") is True
        and live.get("versionId")
        and live["versionId"] == live.get("activeVersionId")
    ):
        raise ValueError("WORKFLOW_IDENTITY_OR_VERSION_DRIFT")
    legacy = f"http://{contract['cluster_ip']}:{contract['port']}"
    targets = {n["name"]: n for n in desired["nodes"] if n["name"] in PATHS}
    seen = set()
    changes = []
    for node in live["nodes"]:
        name = node["name"]
        if name not in targets:
            if node["type"] == "n8n-nodes-base.httpRequest":
                raise ValueError("UNEXPECTED_HTTP_STAGE")
            continue
        target = targets[name]
        if (
            name in seen
            or node["id"] != target["id"]
            or node["type"] != target["type"]
            or node["parameters"].get("method") != "POST"
            or node.get("retryOnFail", False)
        ):
            raise ValueError("STAGE_IDENTITY_OR_POLICY_DRIFT")
        seen.add(name)
        before = node["parameters"].get("url")
        after = target["parameters"]["url"]
        if before == after:
            continue
        if before != legacy + "/" + PATHS[name]:
            raise ValueError("UNEXPECTED_STAGE_URL")
        changes.append({"nodeId": node["id"], "from": before, "to": after})
    if seen != set(PATHS) or len(changes) not in (0, len(PATHS)):
        raise ValueError("INCOMPLETE_OR_MIXED_STAGES")
    return {
        "workflowId": WORKFLOW_ID,
        "expectedVersionId": live["versionId"],
        "changes": changes,
    }


if __name__ == "__main__":
    payload = json.load(sys.stdin)
    print(json.dumps(plan(payload["workflow"], payload["service"])))
