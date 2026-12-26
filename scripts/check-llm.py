"""Smoke-check an OpenAI-compatible LLM inference endpoint."""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from http import HTTPStatus
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Sequence
from urllib.response import addinfourl

BASE_URL = os.environ.get("LLM_BASE_URL", "http://127.0.0.1:8000/v1").rstrip("/")
API_KEY = os.environ.get("LLM_API_KEY", "")
MODEL = os.environ.get("LLM_MODEL", "muse-glimmer-1.5-30b")
TIMEOUT = 180
OLD_CONTEXT_LIMIT = 8192


def _g(value: object) -> "dict[str, object]":
    """Narrow one decoded API mapping."""
    return cast("dict[str, object]", value)


def _l(value: object) -> "list[object]":
    """Narrow one decoded API list."""
    return cast("list[object]", value)


def _g_or_none(value: object) -> "dict[str, object] | None":
    """Narrow an optional decoded API mapping."""
    if value is None:
        return None
    return cast("dict[str, object]", value)


def require(condition: object, message: str) -> None:
    """Raise an error when a required condition is not met."""
    if not condition:
        raise ValueError(message)


def request(path: str, payload: object = None) -> addinfourl:
    """Issue one JSON API request and return the open response."""
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"}
    opened = urllib.request.urlopen(
        urllib.request.Request(f"{BASE_URL}/{path}", data=data, headers=headers),
        timeout=TIMEOUT,
    )
    return cast("addinfourl", opened)


def report(name: str, started: float, usage: "dict[str, object] | None" = None) -> None:
    """Report one passed check with its elapsed time and token counts."""
    tokens = ""
    if usage:
        tokens = (
            f"; tokens in={usage.get('prompt_tokens', '?')}"
            f" out={usage.get('completion_tokens', '?')}"
        )
    print(f"PASS {name}: {time.monotonic() - started:.2f}s{tokens}", flush=True)


def complete(messages: "Sequence[object]", **options: object) -> "dict[str, object]":
    """Send one chat completion and return its untruncated response."""
    payload: dict[str, object] = {
        "model": MODEL,
        "messages": messages,
        "max_tokens": 256,
        "temperature": 0,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    payload.update(options)
    payload = {
        "model": MODEL,
        "messages": messages,
        "max_tokens": 256,
        "temperature": 0,
        "chat_template_kwargs": {"enable_thinking": False},
        **options,
    }
    with request("chat/completions", payload) as response:
        result = cast("dict[str, object]", json.load(response))
    require(bool(result.get("choices")), "Response has no choices")
    require(
        _g(_l(result["choices"])[0]).get("finish_reason") != "length",
        "Response was truncated",
    )
    return result


def main() -> None:
    """Run the command-line entry point."""
    require(bool(API_KEY), "LLM_API_KEY must be set")
    started = time.monotonic()
    try:
        with urllib.request.urlopen(f"{BASE_URL}/models", timeout=TIMEOUT):
            msg = "API accepted a request without its bearer key"
            raise ValueError(msg)
    except urllib.error.HTTPError as error:
        require(
            error.code == HTTPStatus.UNAUTHORIZED,
            f"Expected unauthenticated HTTP 401, received {error.code}",
        )
    report("API authentication", started)

    started = time.monotonic()
    with request("models") as response:
        models = json.load(response)
    require(
        MODEL in {item["id"] for item in models.get("data", [])},
        "Requested model is missing",
    )
    report("model listing", started)

    started = time.monotonic()
    coding_prompt = (
        "Write a Python function add(a, b) that returns their sum. Return only the function."
    )
    result = complete([{"role": "user", "content": coding_prompt}])
    first_choice = _g(_l(result["choices"])[0])
    content = str(_g(first_choice["message"]).get("content") or "")
    require(
        "def add(" in content and "return" in content and "+" in content,
        "Coding response lacks the requested function",
    )
    report("coding response", started, _g_or_none(result.get("usage")))

    started = time.monotonic()
    done = False
    content = ""
    usage: dict[str, object] | None = None
    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content": "Say hello in one short sentence."}],
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_tokens": 64,
        "temperature": 0,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    with request("chat/completions", payload) as response:
        require(
            "text/event-stream" in response.headers.get("Content-Type", ""),
            "Response is not SSE",
        )
        for raw_line in response:
            require(time.monotonic() - started < TIMEOUT, "Streaming exceeded time limit")
            line = raw_line.decode().strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                done = True
                break
            event: dict[str, object] = json.loads(data)
            require("error" not in event, "Streaming response contains an error")
            usage = _g_or_none(event.get("usage")) or usage
            for raw_choice in _l(event.get("choices", [])):
                choice = _g(raw_choice)
                require(
                    choice.get("finish_reason") != "length",
                    "Streaming response was truncated",
                )
                content += str(_g(choice.get("delta") or {}).get("content") or "")
    require(done and bool(content.strip()), "Streaming lacked content or [DONE]")
    report("SSE streaming", started, usage)

    tools = [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Get the current weather for a city.",
                "parameters": {
                    "type": "object",
                    "properties": {"city": {"type": "string"}},
                    "required": ["city"],
                    "additionalProperties": False,
                },
            },
        }
    ]
    messages: list[object] = [
        {
            "role": "system",
            "content": (
                "Use get_weather for current weather. Pass the city name in English. "
                "Report its temperature exactly after receiving the result."
            ),
        },
        {
            "role": "user",
            "content": "What is the current weather in Moscow? Use the available tool.",
        },
    ]
    started = time.monotonic()
    result = complete(messages, tools=tools, tool_choice="auto")
    tool_choice = _g(_l(result["choices"])[0])
    message = _g(tool_choice["message"])
    calls = _l(message.get("tool_calls") or [])
    require(
        tool_choice.get("finish_reason") == "tool_calls" and len(calls) == 1,
        "Expected one automatic tool call",
    )
    call = _g(calls[0])
    require(
        bool(call.get("id")) and call.get("type") == "function",
        "Invalid tool call envelope",
    )
    tool = _g(call["function"])
    require(tool["name"] == "get_weather", "Unexpected tool name")
    arguments = json.loads(cast("str", tool["arguments"]))
    require(arguments == {"city": "Moscow"}, "Unexpected weather tool arguments")
    report("automatic tool call", started, _g_or_none(result.get("usage")))

    assistant_turn: dict[str, object] = {
        "role": "assistant",
        "content": message.get("content"),
        "tool_calls": calls,
    }
    messages.append(assistant_turn)
    tool_turn: dict[str, object] = {
        "role": "tool",
        "tool_call_id": call["id"],
        "content": json.dumps(
            {
                "city": "Moscow",
                "temperature_c": 17,
                "condition": "sunny",
                "synthetic_test_data": True,
            }
        ),
    }
    messages.append(tool_turn)
    started = time.monotonic()
    result = complete(messages, tools=tools, tool_choice="none")
    message = _g(_g(_l(result["choices"])[0])["message"])
    require(
        not message.get("tool_calls") and "17" in str(message.get("content") or ""),
        "Continuation did not use the supplied tool result",
    )
    report("tool result continuation", started, _g_or_none(result.get("usage")))

    if os.environ.get("LLM_TEST_LONG_CONTEXT") == "1":
        started = time.monotonic()
        context = "\n".join(
            f"def function_{index}(value): return value + {index}"
            for index in range(int(os.environ.get("LLM_LONG_CONTEXT_LINES", "700")))
        )
        result = complete(
            [
                {
                    "role": "user",
                    "content": (
                        "CONTEXT_CHECK_VALUE = violet-river-7291\n"
                        + context
                        + "\nReturn only the value of CONTEXT_CHECK_VALUE"
                        " from the beginning of this message."
                    ),
                }
            ],
            max_tokens=int(os.environ.get("LLM_LONG_CONTEXT_MAX_OUTPUT_TOKENS", "8192")),
        )
        usage = _g(result.get("usage") or {})
        require(
            cast("int", usage.get("prompt_tokens", 0)) > OLD_CONTEXT_LIMIT,
            "Long-context check did not exceed the old 8K limit",
        )
        final_choice = _g(_l(result["choices"])[0])
        recovered = str(_g(final_choice["message"]).get("content") or "")
        require(
            "violet-river-7291" in recovered,
            "Long-context response did not recover the value from the beginning",
        )
        report("long context", started, usage)


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as error:
        print(f"FAIL HTTP {error.code}", file=sys.stderr)
        sys.exit(1)
    except (ValueError, KeyError, TypeError, IndexError, OSError) as error:
        detail = str(error).replace(API_KEY, "[REDACTED]") if API_KEY else str(error)
        print(f"FAIL {detail}", file=sys.stderr)
        sys.exit(1)
