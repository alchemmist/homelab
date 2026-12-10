"""Verify native publication by comparing private before/after workflow reads in memory."""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from typing import cast

from plan_service_dns import plan
from service_endpoint import PATHS


def expected_nodes(
    before: dict[str, object], service: dict[str, object]
) -> list[dict[str, object]]:
    """Derive nodes from the live preimage rather than importing a template over it."""
    change = plan(before, service)
    change_list = cast("list[dict[str, object]]", change["changes"])
    replacements = {item["nodeId"]: item for item in change_list}
    if len(replacements) != len(PATHS):
        msg = "EXPECTED_LEGACY_PREIMAGE"
        raise ValueError(msg)
    nodes = deepcopy(cast("list[dict[str, object]]", before["nodes"]))
    for node in nodes:
        if node["id"] in replacements:
            item = replacements.pop(node["id"])
            params = cast("dict[str, object]", node["parameters"])
            if params.get("url") != item.get("from"):
                msg = "PREIMAGE_MISMATCH"
                raise ValueError(msg)
            params["url"] = item["to"]
    if replacements:
        msg = "MISSING_TARGET_NODE"
        raise ValueError(msg)
    return nodes


def verify(
    before: dict[str, object], after: dict[str, object], service: dict[str, object]
) -> dict[str, object]:
    """Require both draft and published nodes and connections to match the intended change."""
    expected = expected_nodes(before, service)
    if plan(after, service)["changes"] or after["versionId"] == before["versionId"]:
        msg = "NEW_PUBLISHED_VERSION_REQUIRED"
        raise ValueError(msg)
    for doc, nodes in (
        (before, before["nodes"]),
        (after, expected),
    ):
        published = cast("dict[str, object]", doc.get("activeVersion") or {})
        if (
            doc["nodes"] != nodes
            or published.get("nodes") != nodes
            or published.get("versionId") != doc.get("activeVersionId")
            or published.get("connections") != doc.get("connections")
        ):
            msg = "PUBLISHED_GRAPH_MISMATCH"
            raise ValueError(msg)
    for field in ("connections", "settings", "pinData", "staticData"):
        if field not in before or field not in after or before[field] != after[field]:
            msg = "WORKFLOW_STATE_DRIFT"
            raise ValueError(msg)
    return {
        "workflowId": after["id"],
        "previousVersionId": before["versionId"],
        "publishedVersionId": after["activeVersionId"],
        "verifiedChanges": len(PATHS),
    }


if __name__ == "__main__":
    payload = cast("dict[str, dict[str, object]]", json.load(sys.stdin))
