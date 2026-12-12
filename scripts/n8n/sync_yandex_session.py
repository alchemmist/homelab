#!/usr/bin/env python3
"""Provision the inactive silent session-maintenance workflow, never credentials."""

import json
from typing import cast

from sync import BASE, CONFIG, api, render_workflow


def main() -> None:
    """Create or update the inactive Yandex session maintenance workflow."""
    template = json.loads((BASE / "docs/n8n/yandex-session-maintenance.json").read_text())
    creds = json.loads((CONFIG / "calendar-credentials.json").read_text())
    w = render_workflow(template, creds, {})
    workflows = cast("list[dict[str, object]]", api("GET", "workflows?limit=250")["data"])
    matches = [x for x in workflows if x["name"] == w["name"]]
    if len(matches) > 1 or (matches and matches[0]["active"]):
        msg = "Ambiguous or active maintenance workflow; refusing to modify"
        raise RuntimeError(msg)
    result = api(
        "PUT" if matches else "POST",
        "workflows/" + cast("str", matches[0]["id"]) if matches else "workflows",
        w,
    )
    print(
        "Session maintenance workflow:",
        result["id"],
        "active:",
        result.get("active", False),
    )


if __name__ == "__main__":
    main()
