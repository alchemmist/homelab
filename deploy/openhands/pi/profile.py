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

connections = [
    c for c in api("llm/provider-connections") if c["display_name"] == "Socrat LiteLLM"
]
[connection] = connections
assert (
    connection["api_key_set"]
    and connection["base_url"] == "http://litellm.llm.svc.cluster.local:4000/v1"
)
llm = {
    "model": "openai/muse-turbo",
    "provider_connection_id": connection["id"],
    "base_url": connection["base_url"],
    "api_mode": "chat",
    "native_tool_calling": True,
    "max_input_tokens": 114688,
    "max_output_tokens": 16384,
    "num_retries": 2,
    "timeout": 1800,
}
api("profiles/muse-turbo", {"llm": llm, "include_secrets": False})
api("profiles/muse-turbo/activate", {})
assert api("profiles")["active_profile"] == "muse-turbo"
assert api("agent-profiles")["active_agent_profile_id"] == profile["id"]
print("Default LLM: muse-turbo")
