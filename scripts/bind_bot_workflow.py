"""Bind one reviewed n8n bot transport offline. Supply references, never token values."""

import argparse
import json
from pathlib import Path
from typing import cast

type _JSON = dict[str, object]


def _reference(value: str | None) -> str:
    """Reject placeholders, values with whitespace and empty credential IDs."""
    if not value or not value.replace("-", "").isalnum():
        msg = "supply the actual n8n credential ID, not the secret or placeholder"
        raise ValueError(msg)
    return value


def bind(document: _JSON, credential_id: str) -> _JSON:
    """Rewrite exactly one dedicated transport credential at the reviewed endpoint."""
    count = 0
    for node in cast("list[_JSON]", document["nodes"]):
        refs = cast("dict[str,_JSON]", node.get("credentials", {}))
        url = cast("_JSON", node.get("parameters", {})).get("url")
        if node["type"] == "CUSTOM.socratAmqpAlertWebhook":
            ref, allowed = refs["socratBotPublisher"], {"ALERT_PUBLISHER_ID"}
        elif url == "http://bot-failures.automation.svc:8080/failure":
            ref, allowed = refs["httpHeaderAuth"], {"FAILURE_PUBLISHER_ID"}
        elif url == "https://bot.socrat.alchemmist.xyz/api/v1/messages":
            ref, allowed = (
                refs["httpHeaderAuth"],
                {"SOCRAT_BOT_FAILURES_ID", "SOCRAT_BOT_ALERTS_ID"},
            )
        else:
            continue
        if ref.get("id") not in allowed:
            msg = "unexpected bot credential reference"
            raise ValueError(msg)
        ref["id"] = _reference(credential_id)
        count += 1
    if count != 1:
        msg = "expected exactly one bot credential placeholder"
        raise ValueError(msg)
    return document


def render(
    document: _JSON, credential_id: str, ingress_id: str | None, worker_id: str | None
) -> _JSON:
    """Also bind the original ingress and SPI worker where present."""
    bound = bind(document, credential_id)
    aliases = {"ALERT_INGRESS_CREDENTIAL_ID": ingress_id, "SPI_WORKER_CREDENTIAL_ID": worker_id}
    for node in cast("list[_JSON]", bound["nodes"]):
        for ref in cast("dict[str,_JSON]", node.get("credentials", {})).values():
            key = cast("str", ref["id"])
            if key in aliases:
                ref["id"] = _reference(aliases[key])
    return bound


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("template", type=Path)
    parser.add_argument("credential_id")
    parser.add_argument("--ingress-id")
    parser.add_argument("--worker-id")
    args = parser.parse_args()
    workflow = render(
        json.loads(args.template.read_text()), args.credential_id, args.ingress_id, args.worker_id
    )
    print(json.dumps(workflow, indent=2))
