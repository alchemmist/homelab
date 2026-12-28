"""Register and select the persistent Pi runtime through Canvas."""

import json
from pathlib import Path
from urllib.request import Request, urlopen

state = Path.home() / ".openhands"
key = (state / "agent-canvas/api-key.txt").read_text().strip()


def api(path: str, body: dict[str, object] | None = None) -> object:
    """Use the local Canvas owner channel without exporting credentials."""
    request = Request(
        "http://127.0.0.1:8000/api/" + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-Session-API-Key": key, "Content-Type": "application/json"},
    )
    with urlopen(request, timeout=30) as response:
        result: object = json.load(response)
        return result


def details(route: str) -> dict[str, object]:
    """Read an object response."""
    value = api(route)
    if not isinstance(value, dict):
        raise TypeError(route)
    return value


path = "agent-profiles/socrat-pi-rtk"
config: dict[str, object] = {
    "agent_kind": "acp",
    "acp_server": "pi",
    "acp_command": str(state / "pi-1.10.0/pi-acp"),
    "mcp_server_refs": [],
    "secret_refs": [],
    "integration_refs": [],
}
api(path, config)
profile = details(path)["profile"]
if not isinstance(profile, dict):
    raise TypeError(path)
if any(profile[k] != v for k, v in config.items()):
    message = "Canvas profile does not match the requested configuration"
    raise RuntimeError(message)
api("agent-profiles/" + profile["id"] + "/activate", {})
if details("settings")["active_agent_profile_id"] != profile["id"]:
    message = "Canvas did not activate the Pi agent"
    raise RuntimeError(message)
print("Active:", profile["name"])

providers = api("llm/provider-connections")
if not isinstance(providers, list):
    raise TypeError(type(providers))
connections = [c for c in providers if c["display_name"] == "Socrat LiteLLM"]
[connection] = connections
if not (
    connection["api_key_set"]
    and connection["base_url"] == "http://litellm.llm.svc.cluster.local:4000/v1"
):
    message = "Unexpected LiteLLM endpoint or missing API key"
    raise RuntimeError(message)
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
if details("profiles")["active_profile"] != "muse-turbo":
    message = "Canvas did not select muse-turbo"
    raise RuntimeError(message)
if details("agent-profiles")["active_agent_profile_id"] != profile["id"]:
    message = "Default agent changed during model selection"
    raise RuntimeError(message)
print("Default LLM: muse-turbo")
