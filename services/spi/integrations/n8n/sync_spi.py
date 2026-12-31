#!/usr/bin/env python3
"""Render SPI workflows. Active workflows require explicit operator deactivation."""

from __future__ import annotations

import copy
import json
import sys
from typing import cast
from urllib.parse import urlencode

from n8n_api import BASE, CONFIG, api


def render(template: dict[str, object], mapping: dict[str, object]) -> dict[str, object]:
    """Deep-copy the workflow and splice the reviewed credential mapping."""
    w = copy.deepcopy(template)
    aliases = {
        "SPI_WORKER_CREDENTIAL_ID": "worker",
        "ALERT_INGRESS_CREDENTIAL_ID": "ingress",
        "SOCRAT_BOT_CREDENTIAL_ID": "bot",
        "SOCRAT_BOT_ALERTS_ID": "bot",
        "ALERT_PUBLISHER_ID": "publisher",
    }
    for n in cast("list[dict[str, object]]", w["nodes"]):
        credentials = cast("dict[str, object]", n.get("credentials", {}))
        for kind, c in credentials.items():
            entry = cast("dict[str, object]", c)
            alias = aliases[cast("str", entry["id"])]
            if not cast("dict[str, object]", mapping.get(alias, {})).get("id"):
                raise RuntimeError("Missing private SPI credential mapping: " + alias)
            credentials[kind] = mapping[alias]
    return w


def sync(relative: str) -> dict[str, object]:
    """Sync one rendered workflow, searching every page before identity.

    SPI triage must never be recreated when its original
    workflow is missing or renamed.
    """
    mapping = json.loads((CONFIG / "spi-credentials.json").read_text())
    template = json.loads((BASE / relative).read_text())
    w = render(template, mapping)
    matches: list[dict[str, object]] = []
    cursor: object | None = None
    seen: set[object] = set()
    while True:
        query: dict[str, object] = {"limit": 250}
        if cursor is not None:
            query["cursor"] = cursor
        page = api("GET", "workflows?" + urlencode(query))
        data = cast("list[dict[str, object]]", page["data"])
        matches.extend(x for x in data if x["name"] == w["name"])
        cursor = page.get("nextCursor")
        if not isinstance(cursor, str) or not cursor:
            break
        if cursor in seen:
            msg = "Repeated workflow pagination cursor"
            raise RuntimeError(msg)
        seen.add(cursor)
    if len(matches) > 1:
        msg = "Ambiguous workflow name"
        raise RuntimeError(msg)
    if relative == "integrations/n8n/triage-workflow.json" and not matches:
        msg = "Existing SPI triage workflow not found; refusing creation"
        raise RuntimeError(msg)
    if w["name"] == "Socrat Alerts" and (not matches or matches[0]["id"] != "b2TlucyOTiZP9CzN"):
        msg = "Original Socrat Alerts missing; refusing creation or alternate identity"
        raise RuntimeError(msg)
    if matches and matches[0]["active"]:
        msg = "Deactivate explicitly before syncing"
        raise RuntimeError(msg)
    result = api(
        "PUT" if matches else "POST",
        "workflows/" + cast("str", matches[0]["id"]) if matches else "workflows",
        {k: w[k] for k in ["name", "nodes", "connections", "settings"]},
    )
    sys.stdout.write(f"Workflow synced inactive: {result['id']} {result['name']}\n")
    return result


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--triage", action="store_true")
    choice.add_argument("--alerts", choices=["http", "amqp"])
    args = parser.parse_args()
    sync(
        "integrations/n8n/triage-workflow.json"
        if args.triage
        else "integrations/n8n/alert-workflow.json"
        if args.alerts == "amqp"
        else "integrations/n8n/alert-workflow-http.json"
    )
