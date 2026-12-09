#!/usr/bin/env python3
"""Bind a native error handler without changing workflow graphs/credentials/state.

No workflow execution, forced retries, SQL writes, credential creation or probes.
"""

import argparse
import copy
import json
from pathlib import Path
from typing import Protocol, cast

from native_api import api

ROOT = Path(__file__).resolve().parents[2]
NAME = "Workflow Failure Alerts"
ALERTS_ID = "b2TlucyOTiZP9CzN"


class N8nApi(Protocol):
    """Callable shape of the n8n workflow API operations bind performs."""

    def __call__(
        self, method: str, path: str, body: dict[str, object] | None = None
    ) -> dict[str, object]:
        """Invoke one n8n workflow API operation and return its parsed payload."""
        ...


def graph(w: dict[str, object]) -> dict[str, object]:
    """Return the workflow's nodes and connections for graph comparison."""
    return {k: w.get(k) for k in ("nodes", "connections")}


def guard(w: dict[str, object], target: str | None) -> None:
    """Refuse binding when another handler is set or the draft differs from published."""
    settings = cast("dict[str, object]", w.get("settings", {}))
    if settings.get("errorWorkflow") not in (None, "", target):
        msg = "Existing error handler differs; refusing overwrite"
        raise RuntimeError(msg)
    published = w.get("activeVersion")
    if w["active"] and (not published or graph(cast("dict[str, object]", published)) != graph(w)):
        msg = "Published graph differs from draft; refusing to publish unrelated changes"
        raise RuntimeError(msg)


def body(w: dict[str, object]) -> dict[str, object]:
    """Deep-copy the mutable workflow fields accepted by the PUT endpoint."""
    return {k: copy.deepcopy(w[k]) for k in ("name", "nodes", "connections", "settings")}


def bind(api: N8nApi, before: dict[str, object], target: str) -> dict[str, object]:
    """Atomically set the errorWorkflow setting after a fresh compare-and-verify cycle.

    The fresh compare happens immediately before mutation because the API
    has no documented CAS. When a bound workflow is active, activation is
    re-issued to reload its timer/webhook registration with the identical
    graph and new settings — no deactivate call, no manual execution, and
    the existing active state is preserved.
    """
    fresh: dict[str, object] = api("GET", "workflows/" + cast("str", before["id"]))
    for k in (
        "name",
        "nodes",
        "connections",
        "settings",
        "active",
        "versionId",
        "activeVersionId",
    ):
        if fresh.get(k) != before.get(k):
            msg = "Concurrent workflow change; stop"
            raise RuntimeError(msg)
    guard(fresh, target)
    if cast("dict[str, object]", fresh.get("settings", {})).get("errorWorkflow") == target:
        return fresh
    request = body(fresh)
    cast("dict[str, object]", request["settings"])["errorWorkflow"] = target
    result = api("PUT", "workflows/" + cast("str", fresh["id"]), request)
    check(before, result, target, verify_static=False)
    if before["active"] and result.get("activeVersionId") != result["versionId"]:
        api(
            "POST",
            "workflows/" + cast("str", before["id"]) + "/activate",
            {"versionId": result["versionId"]},
        )
    after = api("GET", "workflows/" + cast("str", before["id"]))
    check(before, after, target)
    if before["active"] and after["activeVersionId"] != result["versionId"]:
        msg = "New settings version not published; stop"
        raise RuntimeError(msg)
    verified: dict[str, object] = after
    return verified


def protected_static(w: dict[str, object]) -> object:
    """Mask native GitHub webhook registration state before comparing staticData.

    Native active-workflow updates delete/recreate GitHub subscriptions, so
    the obsolete signing secret is never restored and drift in other node
    state is not suppressed.
    """
    state = copy.deepcopy(w.get("staticData"))
    if not isinstance(state, dict):
        return state
    for node in cast("list[dict[str, object]]", w["nodes"]):
        if node.get("type") != "n8n-nodes-base.githubTrigger":
            continue
        data = state.get("node:" + cast("str", node["name"]))
        if not isinstance(data, dict):
            continue
        for key in ("webhookId", "webhookSecret"):
            if key in data:
                data[key] = "<native-registration>"
    return state


def check(
    before: dict[str, object],
    after: dict[str, object],
    target: str,
    *,
    verify_static: bool = True,
) -> None:
    """Verify the workflow is unchanged except for the freshly bound error handler.

    PUT returns an entity whose hook staticData may be transient during native
    registration; only the authoritative GET readback verifies durable state.
    """
    if (
        graph(before) != graph(after)
        or before["name"] != after["name"]
        or before["active"] != after["active"]
    ):
        msg = "Workflow graph/identity/state drift; stop"
        raise RuntimeError(msg)
    expected = {**cast("dict[str, object]", before["settings"]), "errorWorkflow": target}
    if after["settings"] != expected:
        msg = "Unexpected settings drift; stop"
        raise RuntimeError(msg)
    if verify_static and protected_static(before) != protected_static(after):
        msg = "Protected workflow static data drift; stop"
        raise RuntimeError(msg)
    for key in ("id", "shared", "tags", "pinData", "meta"):
        if key in before and key in after and before[key] != after[key]:
            msg = "Protected workflow field drift; stop"
            raise RuntimeError(msg)


def main() -> None:
    """Plan or apply binding the failure-alert workflow as the n8n error handler.

    The Error Trigger is called by native error hooks even while the handler
    is inactive, and only metadata receipts are persisted — never the raw
    failed-run payload or credentials.
    """
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply", action="store_true")
    args = p.parse_args()
    listing = api("GET", "workflows?limit=250")
    if listing.get("nextCursor"):
        msg = "Workflow enumeration incomplete"
        raise RuntimeError(msg)
    rows = [w for w in cast("list[dict[str, object]]", listing["data"]) if not w.get("isArchived")]
    matches = [w for w in rows if w["name"] == NAME]
    if len(matches) > 1:
        msg = "Ambiguous handler identity"
        raise RuntimeError(msg)
    target = cast("str", matches[0]["id"]) if matches else None
    targets = [api("GET", "workflows/" + cast("str", w["id"])) for w in rows if w["id"] != target]
    for w in targets:
        guard(w, target)
    if not args.apply:
        print(json.dumps({"mode": "plan", "workflows": len(targets), "existing_handler": target}))
        return
    alerts = next(w for w in targets if w["id"] == ALERTS_ID)
    delivery = next(
        n
        for n in cast("list[dict[str, object]]", alerts["nodes"])
        if n["name"] == "Post Telegram Message"
    )
    template = json.loads((ROOT / "docs/n8n/workflow-failure-alerts.json").read_text())
    template["nodes"][-1]["credentials"] = copy.deepcopy(delivery["credentials"])
    if target:
        saved = api("GET", "workflows/" + target)
        settings = cast("dict[str, object]", saved["settings"])
        if (
            graph(saved) != graph(template)
            or saved["name"] != NAME
            or saved["active"]
            or settings.get("errorWorkflow")
            or any(settings.get(k) != v for k, v in template["settings"].items())
        ):
            msg = "Handler drift; refusing replacement"
            raise RuntimeError(msg)
    else:
        saved = api("POST", "workflows", body(template))
        target = cast("str", saved["id"])
        settings = cast("dict[str, object]", saved["settings"])
        if saved["active"] or settings.get("errorWorkflow"):
            msg = "Handler must have no recursive error target"
            raise RuntimeError(msg)
    handler = target
    result = []
    for w in targets:
        a = bind(api, w, handler)
        result.append({"id": a["id"], "active": a["active"], "errorWorkflow": handler})
        print(
            json.dumps({"configured": a["id"], "active": a["active"], "handler": handler}),
            flush=True,
        )
    print(json.dumps({"handler": handler, "covered": len(result), "manual_executions": 0}))


if __name__ == "__main__":
    main()
