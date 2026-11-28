"""Run inside Canvas via `kubectl -n openhands exec -i openhands-0 -- python -`.

Creates/activates a dedicated native agent profile; no LLM key or global edit.
"""

import json
import pathlib
import urllib.request
from typing import cast

CONDENSER_MAX_TOKENS = 9000

key = pathlib.Path.home().joinpath(".openhands/agent-canvas/api-key.txt").read_text().strip()


def api(path: str, body: dict[str, object] | None = None, method: str | None = None) -> object:
    """Call the reviewed local agent API with the canvas session key."""
    req = urllib.request.Request(
        "http://127.0.0.1:8000/api/" + path,
        headers={"X-Session-API-Key": key, "Content-Type": "application/json"},
        data=None if body is None else json.dumps(body).encode(),
        method=method,
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


name = "socrat-compact-code"
profile: dict[str, object] = {
    "agent_kind": "openhands",
    "llm_profile_ref": "v-deepseek-uc",
    "tools": [{"name": "terminal"}, {"name": "file_editor"}],
    "mcp_server_refs": [],
    "secret_refs": [],
    "integration_refs": [],
    "public_skills": [],
    "condenser": {
        "enabled": True,
        "max_size": 32,
        "max_tokens": CONDENSER_MAX_TOKENS,
        "keep_first": 1,
    },
    "system_message_suffix": "Keep tool output short. Do not request tokens or merge. "
    "Keep progress in workspace files.",
}
if __name__ == "__main__":
    listing = cast("list[dict[str, object]]", api("profiles"))
    if not any(p["name"] == profile["llm_profile_ref"] for p in listing):
        msg = "Referenced LLM profile is missing from the agent API"
        raise RuntimeError(msg)
    profiles = cast(
        "list[dict[str, object]]", cast("dict[str, object]", api("agent-profiles"))["profiles"]
    )
    p = next((x for x in profiles if x["name"] == name), None)
    if p is not None:
        existing = cast(
            "dict[str, object]", cast("dict[str, object]", api("agent-profiles/" + name))["profile"]
        )
        drift = []
        if existing["llm_profile_ref"] != profile["llm_profile_ref"]:
            drift.append("llm_profile_ref")
        if cast("dict[str, object]", existing["condenser"])["max_tokens"] != CONDENSER_MAX_TOKENS:
            drift.append("condenser max_tokens")
        if [t["name"] for t in cast("list[dict[str, object]]", existing["tools"])] != [
            "terminal",
            "file_editor",
        ]:
            drift.append("tools")
        if drift:
            msg = "Existing compact profile drift: " + ", ".join(drift)
            raise RuntimeError(msg)
    else:
        api("agent-profiles/" + name, profile)
    p = cast(
        "dict[str, object]", cast("dict[str, object]", api("agent-profiles/" + name))["profile"]
    )
    api("agent-profiles/" + cast("str", p["id"]) + "/activate", {})
    print("Active", name, p["id"])
