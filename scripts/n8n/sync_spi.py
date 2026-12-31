#!/usr/bin/env python3
"""Render SPI workflows. Active workflows require explicit operator deactivation."""

import copy
import json
from typing import cast
from urllib.parse import urlencode

from sync import BASE, CONFIG, api


def render(template: dict[str, object], mapping: dict[str, object]) -> dict[str, object]:
    """Bind private SPI credentials from the mapping into a workflow copy."""
    w: dict[str, object] = copy.deepcopy(template)
    aliases = {
        "SPI_WORKER_CREDENTIAL_ID": "worker",
        "ALERT_INGRESS_CREDENTIAL_ID": "ingress",
        "SOCRAT_BOT_CREDENTIAL_ID": "bot",
        "SOCRAT_BOT_ALERTS_ID": "bot",
        "ALERT_PUBLISHER_ID": "publisher",
    }
    for n in cast("list[dict[str, object]]", w["nodes"]):
        for kind, c in list(cast("dict[str, object]", n.get("credentials", {})).items()):
            alias = aliases[cast("str", cast("dict[str, object]", c)["id"])]
            if not cast("dict[str, object]", mapping.get(alias, {})).get("id"):
                raise RuntimeError("Missing private SPI credential mapping: " + alias)
            cast("dict[str, object]", n["credentials"])[kind] = mapping[alias]
    return w


def sync(relative: str) -> dict[str, object]:
    """Upsert the reviewed workflow inactive, refusing ambiguous or active matches.

    Every page is searched before resolving identity: SPI
    triage must never be recreated when its original workflow
    is missing or renamed.
    """
    mapping = json.loads((CONFIG / "spi-credentials.json").read_text())
    template = json.loads((BASE / relative).read_text())
    w = render(template, mapping)
    matches: list[dict[str, object]] = []
    cursor: str | None = None
    seen: set[str] = set()
    while True:
        query: dict[str, str | int] = {"limit": 250}
        if cursor:
            query["cursor"] = cursor
        page = api("GET", "workflows?" + urlencode(query))
        matches.extend(
            x for x in cast("list[dict[str, object]]", page["data"]) if x["name"] == w["name"]
        )
        cursor = cast("str | None", page.get("nextCursor"))
        if not cursor:
            break
        if cursor in seen:
            msg = "Repeated workflow pagination cursor"
            raise RuntimeError(msg)
        seen.add(cursor)
    if len(matches) > 1:
        msg = "Ambiguous workflow name"
        raise RuntimeError(msg)
    if relative == "docs/n8n/spi/triage-workflow.json" and not matches:
        msg = "Existing SPI triage workflow not found; refusing creation"
        raise RuntimeError(msg)
    if w["name"] == "Socrat Alerts" and (not matches or matches[0]["id"] != "b2TlucyOTiZP9CzN"):
        msg = "Original Socrat Alerts missing; refusing creation or alternate identity"
        raise RuntimeError(msg)
    if matches and matches[0]["active"]:
        msg = "Deactivate explicitly before syncing"
        raise RuntimeError(msg)
    result: dict[str, object] = api(
        "PUT" if matches else "POST",
        "workflows/" + cast("str", matches[0]["id"]) if matches else "workflows",
        {k: w[k] for k in ["name", "nodes", "connections", "settings"]},
    )
    print("Workflow synced inactive:", result["id"], result["name"])
    return result


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--triage", action="store_true")
    choice.add_argument("--alerts", choices=["http", "amqp"])
    args = parser.parse_args()
    sync(
        "docs/n8n/spi/triage-workflow.json"
        if args.triage
        else "docs/n8n/socrat-bot/workflow.json"
        if args.alerts == "amqp"
        else "scripts/n8n/rollback/alerts.json"
    )
