"""Verify native publication by comparing private before/after workflow reads in memory."""

import json
import sys
from copy import deepcopy

from plan_service_dns import PATHS, plan


def expected_nodes(before, service):
    """Derive nodes from the live preimage rather than importing a template over it."""
    change = plan(before, service)
    replacements = {item["nodeId"]: item for item in change["changes"]}
    if len(replacements) != len(PATHS):
        raise ValueError("EXPECTED_LEGACY_PREIMAGE")
    nodes = deepcopy(before["nodes"])
    for node in nodes:
        if node["id"] in replacements:
            item = replacements.pop(node["id"])
            if node["parameters"]["url"] != item["from"]:
                raise ValueError("PREIMAGE_MISMATCH")
            node["parameters"]["url"] = item["to"]
    if replacements:
        raise ValueError("MISSING_TARGET_NODE")
    return nodes


def verify(before, after, service):
    """Require both draft and published nodes and connections to match the intended change."""
    expected = expected_nodes(before, service)
    if plan(after, service)["changes"] or after["versionId"] == before["versionId"]:
        raise ValueError("NEW_PUBLISHED_VERSION_REQUIRED")
    for doc, nodes in ((before, before["nodes"]), (after, expected)):
        published = doc.get("activeVersion") or {}
        if (
            doc["nodes"] != nodes
            or published.get("nodes") != nodes
            or published.get("versionId") != doc["activeVersionId"]
            or published.get("connections") != doc["connections"]
        ):
            raise ValueError("PUBLISHED_GRAPH_MISMATCH")
    for field in ("connections", "settings", "pinData", "staticData"):
        if field not in before or field not in after or before[field] != after[field]:
            raise ValueError("WORKFLOW_STATE_DRIFT")
    return {
        "workflowId": after["id"],
        "previousVersionId": before["versionId"],
        "publishedVersionId": after["activeVersionId"],
        "verifiedChanges": len(PATHS),
    }


if __name__ == "__main__":
    payload = json.load(sys.stdin)
    print(json.dumps(verify(payload["before"], payload["after"], payload["service"])))
