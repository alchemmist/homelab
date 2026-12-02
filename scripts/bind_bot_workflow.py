"""Render an offline n8n template with its instance-specific credential reference."""

import argparse
import json
from pathlib import Path
from typing import cast

type _JSON = dict[str, object]


def bind(document: _JSON, credential_id: str) -> _JSON:
    """Rewrite the single bot credential placeholder with the instance's real ID."""
    if not credential_id.isalnum() and not credential_id.replace("-", "").isalnum():
        msg = "supply the actual n8n credential ID, not the secret or placeholder"
        raise ValueError(msg)
    count = 0
    for item in cast("list[object]", document["nodes"]):
        node = cast("_JSON", item)
        ref = cast("_JSON", cast("_JSON", node.get("credentials", {})).get("httpHeaderAuth", {}))
        if cast("str", cast("_JSON", node.get("parameters", {})).get("url", "")).startswith(
            "https://bot.socrat.alchemmist.xyz/api/"
        ):
            if ref.get("id") not in {"SOCRAT_BOT_FAILURES_ID", "SOCRAT_BOT_ALERTS_ID"}:
                msg = "unexpected bot credential reference"
                raise ValueError(msg)
            ref["id"] = credential_id
            count += 1
    if count != 1:
        msg = "expected exactly one bot credential placeholder"
        raise ValueError(msg)
    return document


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("template", type=Path)
    parser.add_argument("credential_id")
    args = parser.parse_args()
    print(json.dumps(bind(json.loads(args.template.read_text()), args.credential_id), indent=2))
