"""Build a revision-bound native save body in memory, without selecting a transport."""

from __future__ import annotations

from copy import deepcopy
from typing import cast

from verify_service_dns import expected_nodes, verify


def forward(before: dict[str, object], service: dict[str, object]) -> dict[str, object]:
    """Prepare only active, nodes and expected revision; refuse ambiguous preimages."""
    nodes = expected_nodes(before, service)
    published = cast("dict[str, object]", before.get("activeVersion") or {})
    if (
        published.get("versionId") != before["versionId"]
        or published.get("nodes") != before["nodes"]
        or published.get("connections") != before.get("connections")
        or not {"settings", "staticData", "pinData"}.issubset(before)
    ):
        msg = "UNVERIFIED_PREIMAGE"
        raise ValueError(msg)
    return {"active": True, "versionId": before["versionId"], "nodes": nodes}


def reverse(
    before: dict[str, object],
    current: dict[str, object],
    service: dict[str, object],
    *,
    published_version: object,
) -> dict[str, object]:
    """Undo only the reviewed DNS save, never compensate over unrelated changes."""
    if not published_version or current.get("versionId") != published_version:
        msg = "ROLLBACK_REVISION_DRIFT"
        raise ValueError(msg)
    verify(before, current, service)
    return {
        "active": True,
        "versionId": current["versionId"],
        "nodes": deepcopy(before["nodes"]),
    }
