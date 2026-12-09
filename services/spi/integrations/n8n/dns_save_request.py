"""Build a revision-bound native save body in memory, without selecting a transport."""

from copy import deepcopy

from verify_service_dns import expected_nodes, verify


def forward(before, service):
    """Prepare only active, nodes and expected revision; refuse ambiguous preimages."""
    nodes = expected_nodes(before, service)
    published = before.get("activeVersion") or {}
    if (
        published.get("versionId") != before["versionId"]
        or published.get("nodes") != before["nodes"]
        or published.get("connections") != before["connections"]
        or not {"settings", "staticData", "pinData"}.issubset(before)
    ):
        raise ValueError("UNVERIFIED_PREIMAGE")
    return {"active": True, "versionId": before["versionId"], "nodes": nodes}


def reverse(before, current, service, *, published_version):
    """Undo only the reviewed DNS save, never compensate over unrelated changes."""
    if not published_version or current.get("versionId") != published_version:
        raise ValueError("ROLLBACK_REVISION_DRIFT")
    verify(before, current, service)
    return {
        "active": True,
        "versionId": current["versionId"],
        "nodes": deepcopy(before["nodes"]),
    }
