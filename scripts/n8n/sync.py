#!/usr/bin/env python3
"""Upsert inactive calendar workflow. Secrets remain outside git."""

import copy
import ipaddress
import json
import os
import re
import subprocess
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

MIN_PRIVATE_ANSWERS = 2

BASE = Path(__file__).resolve().parents[2]
CONFIG = Path.home() / ".config/n8n"


HOST = "n8n.socrat.alchemmist.xyz"
PRIVATE_RESOLVERS = ("10.250.0.1", "10.250.0.3", "10.250.0.2")


def api_address() -> str:
    """Require two matching private answers and no conflicting successful response."""
    override = os.environ.get("N8N_API_RESOLVE_ADDRESS")
    if override is not None:
        return str(ipaddress.IPv4Address(override))
    answers: list[str] = []
    for server in PRIVATE_RESOLVERS:
        try:
            reply = subprocess.run(
                [
                    "dig",
                    "+short",
                    "+nosearch",
                    "+time=2",
                    "+tries=1",
                    "@" + server,
                    HOST + ".",
                    "A",
                ],
                env={"HOME": "/dev/null", "PATH": os.environ.get("PATH", os.defpath)},
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
        except subprocess.TimeoutExpired:
            continue
        if reply.returncode:
            continue
        rows = reply.stdout.split()
        if len(rows) != 1:
            msg = "Expected one private n8n DNS address"
            raise RuntimeError(msg)
        address = ipaddress.IPv4Address(rows[0])
        if address not in ipaddress.IPv4Network("10.250.0.0/24"):
            msg = "Unexpected n8n DNS network"
            raise RuntimeError(msg)
        answers.append(str(address))
    if len(answers) < MIN_PRIVATE_ANSWERS or len(set(answers)) != 1:
        msg = "Private n8n DNS unavailable or inconsistent"
        raise RuntimeError(msg)
    return answers[0]


def transport() -> list[str]:
    """Connect directly to the checked address, keeping the original HTTPS identity."""
    return [
        "curl",
        "-q",
        "--noproxy",
        "*",
        "--fail-with-body",
        "-sS",
        "--connect-timeout",
        "5",
        "--max-time",
        "30",
        "--resolve",
        f"{HOST}:443:{api_address()}",
    ]


def api(method: str, path: str, body: object | None = None) -> dict[str, object]:
    """Call the private n8n REST API via curl and return parsed JSON."""
    cmd = [
        *transport(),
        "-X",
        method,
        "-H",
        "X-N8N-API-KEY: " + (CONFIG / "api-key").read_text().strip(),
        "-H",
        "Content-Type: application/json",
        f"https://{HOST}/api/v1/" + path,
    ]
    if body is not None:
        cmd += ["--data-binary", "@-"]
    r = subprocess.run(
        cmd,
        input=json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        if body is not None
        else None,
        text=True,
        capture_output=True,
        check=False,
    )
    if r.returncode:
        raise RuntimeError("API request failed: " + method + " " + path)
    payload: dict[str, object] = json.loads(r.stdout) if r.stdout else {}
    return payload


def render_workflow(
    template: "dict[str, object]",
    creds: "dict[str, object]",
    calendar: "dict[str, object]",
) -> "dict[str, object]":
    """Materialize credentials and calendar selection into a workflow copy."""
    template_nodes = cast("list[dict[str, object]]", template["nodes"])
    used = {k for n in template_nodes for k in cast("dict[str, object]", n.get("credentials", {}))}
    for kind in used:
        mapping = cast("dict[str, object]", creds.get(kind, {}))
        if not mapping.get("id"):
            raise RuntimeError("Missing credential mapping: " + kind)
    raw_ids = calendar.get("calendar_ids", ["primary"])
    ids = cast("list[object]", raw_ids)
    if not isinstance(raw_ids, list) or not ids or not all(isinstance(x, str) and x for x in ids):
        msg = "calendar_ids must be a nonempty list of calendar IDs"
        raise RuntimeError(msg)
    w: dict[str, object] = copy.deepcopy(template)
    for n in cast("list[dict[str, object]]", w["nodes"]):
        if n["name"] == "Select Calendars":
            cast("dict[str, object]", n["parameters"])["jsCode"] = (
                "return " + json.dumps(ids) + ".map(calendarId => ({ json: { calendarId } }));"
            )
        for kind in cast("dict[str, object]", n.get("credentials", {})):
            cast("dict[str, object]", n["credentials"])[kind] = creds[kind]
    require_yandex_policy(w)
    return w


def require_yandex_policy(workflow: "dict[str, object]") -> None:
    """Enforce that Yandex nodes only perform reviewed, token-authenticated actions."""
    for node in cast("list[dict[str, object]]", workflow["nodes"]):
        if node["type"] == "CUSTOM.yandexStation" and set(
            cast("dict[str, object]", node.get("credentials", {}))
        ) != {"yandexStationApi"}:
            msg = "Automatic Yandex node requires encrypted x-token credentials"
            raise RuntimeError(msg)
        if node["type"] != "n8n-nodes-base.httpRequest":
            continue
        params = cast("dict[str, object]", node.get("parameters", {}))
        url = urlsplit(cast("str", params.get("url", "")))
        if (
            url.scheme != "https"
            or url.netloc != "api.iot.yandex.net"
            or params.get("genericAuthType") != "httpHeaderAuth"
            or params.get("method") != "POST"
            or not re.fullmatch(r"/v1[.]0/scenarios/[A-Za-z0-9_-]+/actions", url.path)
            or url.query
            or url.fragment
        ):
            msg = "Only public Yandex scenario execution with token credentials is allowed"
            raise RuntimeError(msg)


def main() -> None:
    """Upsert the inactive calendar workflow from the reviewed local template."""
    mapping = CONFIG / "calendar-credentials.json"
    if not mapping.exists():
        msg = "Create credentials in n8n and provide ~/.config/n8n/calendar-credentials.json"
        raise RuntimeError(msg)
    creds = json.loads(mapping.read_text())
    calendar_config = CONFIG / "calendar-config.json"
    calendar = json.loads(calendar_config.read_text()) if calendar_config.exists() else {}
    template = json.loads((BASE / "docs/n8n/calendar-voice-reminder.json").read_text())
    require_yandex_policy(template)
    w = render_workflow(template, creds, calendar)
    body = {k: w[k] for k in ["name", "nodes", "connections", "settings"]}
    data = cast("list[dict[str, object]]", api("GET", "workflows?limit=250")["data"])
    existing = [x for x in data if x["name"] == w["name"]]
    if len(existing) > 1:
        msg = "Duplicate workflow names; refusing to update"
        raise RuntimeError(msg)
    if existing and existing[0]["active"]:
        msg = "Workflow is active; deactivate explicitly before sync"
        raise RuntimeError(msg)
    result = api(
        "PUT" if existing else "POST",
        "workflows/" + cast("str", existing[0]["id"]) if existing else "workflows",
        body,
    )
    print("Workflow:", result["id"], "active:", result.get("active", False))
    print("Google credential:", creds["googleCalendarOAuth2Api"]["id"])


if __name__ == "__main__":
    main()
