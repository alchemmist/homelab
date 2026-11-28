"""Smoke-check the LiteLLM proxy service running in the llm namespace."""

import base64
import json
import os
import subprocess
import urllib.error
import urllib.request
from http import HTTPStatus
from typing import cast


def kubectl(*args: str) -> str:
    """Perform the kubectl operation."""
    return subprocess.check_output(["kubectl", "-n", "llm", *args], text=True)


MODEL = os.environ.get("LLM_MODEL", "qwen3.8-27b")

secret = json.loads(kubectl("get", "secret", "litellm-env", "-o", "json"))
master = base64.b64decode(secret["data"]["LITELLM_MASTER_KEY"]).decode()
ip = kubectl("get", "svc", "litellm", "-o", "jsonpath={.spec.clusterIP}")
base = "http://" + ip + ":4000"
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def request(path: str, key: str | None = None, data: dict[str, object] | None = None) -> object:
    """Perform the HTTP request and return its response."""
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(
        base + path,
        headers=headers,
        data=None if data is None else json.dumps(data).encode(),
    )
    with opener.open(req, timeout=180) as response:
        return json.load(response)


try:
    request("/v1/models")
    msg = "Unauthenticated API request succeeded"
    raise AssertionError(msg)
except urllib.error.HTTPError as exc:
    if exc.code != HTTPStatus.UNAUTHORIZED:
        msg = "Unauthenticated API request was rejected with a different status"
        raise RuntimeError(msg) from exc
print("unauthenticated API: 401")
result = cast(
    "dict[str, object]",
    request(
        "/key/generate",
        master,
        {
            "models": [MODEL],
            "key_alias": "deployment-verification",
            "duration": "10m",
            "rpm_limit": 5,
        },
    ),
)
key = cast("str", result["key"])
try:
    models = request("/v1/models", key)
    listing = cast("list[object]", cast("dict[str, object]", models)["data"])
    if not any(cast("dict[str, object]", m)["id"] == MODEL for m in listing):
        msg = "Issued virtual key cannot list the model"
        raise RuntimeError(msg)
    result = cast(
        "dict[str, object]",
        request(
            "/v1/chat/completions",
            key,
            {
                "model": MODEL,
                "messages": [
                    {
                        "role": "user",
                        "content": "What is 2 + 2? Reply with the answer only.",
                    }
                ],
                "max_tokens": 64,
                "temperature": 0,
                "chat_template_kwargs": {"enable_thinking": False},
            },
        ),
    )
    choices = cast("list[object]", result["choices"])
    first = choices[0] if choices else {}
    message = cast("dict[str, object]", cast("dict[str, object]", first)["message"])
    content = cast("str", message["content"])
    if content.strip() != "4":
        msg = "Unexpected arithmetic response"
        raise RuntimeError(msg)
    print("virtual key inference:", content)
finally:
    request("/key/delete", master, {"keys": [key]})
print("temporary key revoked")
