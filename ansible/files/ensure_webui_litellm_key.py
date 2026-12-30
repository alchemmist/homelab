"""Ensure the WebUI virtual API key for a model exists in Kubernetes."""

import argparse
import base64
import hashlib
import json
import subprocess
import urllib.request
from typing import cast

from controller_service import LITELLM_HOST, check_litellm_route, litellm_transport

parser = argparse.ArgumentParser()
parser.add_argument("--model", action="append")
parser.add_argument(
    "--check-route",
    action="store_true",
    help="Check only DNS and anonymous rejection; do not read credentials or change state",
)
args = parser.parse_args()
desired_models = args.model or ["muse-glimmer-1.5-30b"]


def kubectl(*argv: str, data: str | None = None) -> str:
    """Run one llm-namespace kubectl subcommand and capture stdout."""
    return subprocess.run(
        ["kubectl", "-n", "llm", *argv], input=data, capture_output=True, text=True, check=True
    ).stdout


base, opener = litellm_transport(["kubectl"])
if args.check_route:
    check_litellm_route(base, opener)
    print("LiteLLM Service DNS verified; anonymous models request rejected with 401")
    raise SystemExit(0)

secret = json.loads(kubectl("get", "secret", "litellm-env", "-o", "json"))
master = base64.b64decode(secret["data"]["LITELLM_MASTER_KEY"]).decode()


def request(path: str, data: "dict[str, object] | None" = None) -> "dict[str, object]":
    """Call the internal LiteLLM endpoint once and return parsed JSON."""
    req = urllib.request.Request(
        base + path,
        data=None if data is None else json.dumps(data).encode(),
        headers={
            "Host": LITELLM_HOST,
            "Authorization": "Bearer " + master,
            "Content-Type": "application/json",
        },
    )
    with opener.open(req, timeout=30) as response:
        return cast("dict[str, object]", json.load(response))


existing = kubectl(
    "get", "secret", "open-webui-litellm", "--ignore-not-found", "-o", "name"
).strip()
if existing:
    client = json.loads(kubectl("get", "secret", "open-webui-litellm", "-o", "json"))
    key = base64.b64decode(client["data"]["api-key"]).decode()
    info = cast(
        "dict[str, object]",
        request("/key/info?key=" + hashlib.sha256(key.encode()).hexdigest())["info"],
    )
    models = cast("list[str]", info.get("models") or [])
    if models and "*" not in models and not set(desired_models) <= set(models):
        request(
            "/key/update", {"key": key, "models": list(dict.fromkeys([*models, *desired_models]))}
        )
        print("updated")
else:
    key = str(
        request("/key/generate", {"key_alias": "open-webui", "models": desired_models})["key"]
    )
    obj = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "open-webui-litellm", "namespace": "llm"},
        "stringData": {"api-key": key},
    }
    kubectl("create", "-f", "-", data=json.dumps(obj))
    print("created")
