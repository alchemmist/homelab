"""Run on socrat-0 via stdin to provision a non-default release agent with a scoped key."""

import base64
import json
import subprocess
import sys
import urllib.request

FALLBACK = sys.argv[1:] == ["--fallback"]
MODEL = "v-deepseek-uc" if FALLBACK else "muse-turbo"
NAME = "openhands-release-deepseek" if FALLBACK else "openhands-release-muse"


def kube(ns: str, *args: str, data: bytes | None = None) -> bytes:
    """Keep credentials off argv and out of logs."""
    return subprocess.check_output(["kubectl", "-n", ns, *args], input=data, timeout=40)


def secret(ns: str, name: str, field: str) -> str | None:
    """Read a single existing credential or return None for an absent object."""
    raw = kube(ns, "get", "secret", name, "--ignore-not-found", "-o", "json")
    return base64.b64decode(json.loads(raw)["data"][field]).decode().strip() if raw else None


CANVAS = """
import json, pathlib, urllib.request, sys

key = (
    pathlib.Path.home()
    .joinpath(".openhands/agent-canvas/api-key.txt")
    .read_text()
    .strip()
)


def api(path, body=None):
    req = urllib.request.Request(
        "http://127.0.0.1:8000/api/" + path,
        data=json.dumps(body).encode() if body else None,
        headers={"Content-Type": "application/json", "X-Session-API-Key": key},
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


model = sys.argv[1]
token = sys.stdin.read().strip()
base = "http://litellm.llm.svc.cluster.local:4000/v1"
with urllib.request.urlopen(
    urllib.request.Request(
        base + "/models", headers={"Authorization": "Bearer " + token}
    ),
    timeout=10,
) as r:
    models = {x["id"] for x in json.load(r)["data"]}
if models != {model}:
    raise RuntimeError("Unexpected model scope")
name = "monori-release-" + model
before = api("agent-profiles")["active_agent_profile_id"]
connections = [x for x in api("llm/provider-connections") if x["display_name"] == name]
if not connections:
    connections = [
        api(
            "llm/provider-connections",
            dict(display_name=name, provider="custom", api_key=token, base_url=base),
        )
    ]
[c] = connections
if not any(x["name"] == name for x in api("profiles")["profiles"]):
    llm = dict(
        model="openai/" + model,
        provider_connection_id=c["id"],
        base_url=base,
        api_mode="chat",
        native_tool_calling=True,
        max_input_tokens=16384 if model == "v-deepseek-uc" else 90000,
        max_output_tokens=8192,
        num_retries=2,
        timeout=1800,
    )
    api("profiles/" + name, dict(llm=llm, include_secrets=False))
if not any(
    x["name"] == name and x["model"] == "openai/" + model
    for x in api("profiles")["profiles"]
):
    raise RuntimeError("Model drift")
if not any(x["name"] == name for x in api("agent-profiles")["profiles"]):
    api(
        "agent-profiles/" + name,
        dict(
            agent_kind="openhands",
            llm_profile_ref=name,
            tools=[{"name": "terminal"}, {"name": "file_editor"}],
            mcp_server_refs=[],
            secret_refs=[],
            integration_refs=[],
            public_skills=[],
            system_message_suffix="Never merge, push main, access secrets or production. "
            "Use scoped publication only.",
        ),
    )
p = api("agent-profiles/" + name)["profile"]
if (
    p["llm_profile_ref"] != name
    or api("agent-profiles")["active_agent_profile_id"] != before
):
    raise RuntimeError("Profile drift")
print("Verified scoped", model, "model, release agent and unchanged default")
"""


def main() -> None:
    """Create only missing resources; do not activate or invoke inference."""
    key = secret("openhands", NAME, "api-key")
    if not key:
        master = secret("llm", "litellm-env", "LITELLM_MASTER_KEY")
        if not master:
            message = "Missing LiteLLM master key"
            raise RuntimeError(message)
        ip = kube("llm", "get", "service", "litellm", "-o", "jsonpath={.spec.clusterIP}").decode()
        req = urllib.request.Request(
            f"http://{ip}:4000/key/generate",
            headers={
                "Authorization": "Bearer " + master,
                "Content-Type": "application/json",
            },
            data=json.dumps(
                {
                    "key_alias": NAME,
                    "models": [MODEL],
                    "rpm_limit": 12,
                    "max_parallel_requests": 1,
                }
            ).encode(),
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            key = json.load(r)["key"]
            if not isinstance(key, str) or not key:
                message = "Missing generated key"
                raise RuntimeError(message)
        obj = {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": NAME},
            "stringData": {"api-key": key},
        }
        kube("openhands", "create", "-f", "-", data=json.dumps(obj).encode())
    print(
        kube(
            "openhands",
            "exec",
            "-i",
            "openhands-0",
            "--",
            "python",
            "-c",
            CANVAS,
            MODEL,
            data=key.encode(),
        )
        .decode()
        .strip()
    )


if __name__ == "__main__":
    main()
