"""Register and select the persistent Pi runtime through Canvas."""

import json
from pathlib import Path
from urllib.request import Request, urlopen

state = Path.home() / ".openhands"
key = (state / "agent-canvas/api-key.txt").read_text().strip()


def api(path, body=None):
    """Use the local Canvas owner channel without exporting credentials."""
    request = Request(
        "http://127.0.0.1:8000/api/" + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-Session-API-Key": key, "Content-Type": "application/json"},
    )
    with urlopen(request, timeout=30) as response:
        return json.load(response)


path = "agent-profiles/socrat-pi-rtk"
config = {
    "agent_kind": "acp",
    "acp_server": "pi",
    "acp_command": str(state / "pi-1.10.0/pi-acp"),
    "mcp_server_refs": [],
    "secret_refs": [],
    "integration_refs": [],
}
api(path, config)
profile = api(path)["profile"]
assert all(profile[k] == v for k, v in config.items())
api("agent-profiles/" + profile["id"] + "/activate", {})
assert api("settings")["active_agent_profile_id"] == profile["id"]
print("Active:", profile["name"])
