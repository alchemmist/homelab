"""Smoke-check the LiteLLM proxy service running in the llm namespace."""

import argparse
import base64
import ipaddress
import json
import os
import subprocess
import urllib.error
import urllib.request
from http import HTTPStatus
from typing import cast, override


def kubectl(*args: str) -> str:
    """Perform the kubectl operation."""
    return subprocess.check_output(["kubectl", "-n", "llm", *args], text=True)


MODEL = os.environ.get("LLM_MODEL", "muse-glimmer-1.5-30b")

SERVICE = "litellm.llm.svc.cluster.local"
PORT = 4000


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never forward a key to another endpoint."""

    @override
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """Refuse all redirect codes."""


def resolve_service() -> str:
    """Use cluster DNS directly on the controller, with independent API verification."""
    spec = json.loads(kubectl("get", "svc", "litellm", "-o", "json"))["spec"]
    if spec.get("type") != "ClusterIP" or not any(
        port["port"] == PORT and port["protocol"] == "TCP" for port in spec["ports"]
    ):
        msg = "Unexpected LiteLLM Service"
        raise ValueError(msg)
    rows = subprocess.check_output(
        ["dig", "+short", "+nosearch", "+time=2", "+tries=1", "@10.43.0.10", SERVICE + ".", "A"],
        text=True,
        timeout=5,
        env={"HOME": "/dev/null", "PATH": os.environ.get("PATH", os.defpath)},
    ).split()
    if (
        len(rows) != 1
        or rows[0] != spec["clusterIP"]
        or ipaddress.IPv4Address(rows[0]) not in ipaddress.IPv4Network("10.43.0.0/16")
    ):
        msg = "Unverified LiteLLM DNS answer"
        raise ValueError(msg)
    return rows[0]


def run(*, inference: bool) -> None:
    """Use one DNS snapshot through key cleanup; the default reads no credentials."""
    base = f"http://{resolve_service()}:{PORT}"
    opener = urllib.request.build_opener(NoRedirect(), urllib.request.ProxyHandler({}))

    def request(path: str, key: str | None = None, data: dict[str, object] | None = None) -> object:
        """Perform the HTTP request and return its response."""
        headers = {"Host": f"{SERVICE}:{PORT}", "Content-Type": "application/json"}
        if key:
            headers["Authorization"] = "Bearer " + key
        req = urllib.request.Request(
            base + path,
            headers=headers,
            data=None if data is None else json.dumps(data).encode(),
        )
        with opener.open(req, timeout=180 if inference else 8) as response:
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
    if not inference:
        return
    secret = json.loads(kubectl("get", "secret", "litellm-env", "-o", "json"))
    master = base64.b64decode(secret["data"]["LITELLM_MASTER_KEY"]).decode()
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--inference",
        action="store_true",
        help="Create a temporary key and request a real completion (requires approval)",
    )
    run(inference=parser.parse_args().inference)
