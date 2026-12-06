"""Guarded Open WebUI tool execution with validation and no-progress tracking."""

import ast
import asyncio
import contextlib
import functools
import hashlib
import json
import sys
from collections.abc import Awaitable, Callable, Iterable, Mapping
from itertools import islice
from typing import NotRequired, TypedDict, cast

from jsonschema import Draft202012Validator, SchemaError, ValidationError

STATE_KEY = "homelab_terminal_validation_guard"
STOP_MESSAGE = (
    "Stopped repeated invalid terminal calls. "
    "Your conversation and files are preserved. "
    "Correct the tool arguments before continuing."
)
MAX_IDENTICAL_FAILURES = 3
MAX_TRACKED_FAILURES = 128
REPEAT_PERIODS = (1, 2, 3)
REPEAT_CYCLES = 3
REPEAT_HISTORY = 64
REPEAT_WARN_MESSAGE = (
    "This exact terminal call sequence was already executed {cycles} times in a row "
    "with identical arguments, so this call was not run again. "
    "Repeating it further will stop the response. "
    "Verify the current state with a different command, or summarize your findings and finish."
)
REPEAT_STOP_MESSAGE = (
    "Stopped repeated identical terminal calls. "
    "Your conversation and files are preserved. "
    "The identical call is repeated without progress; "
    "describe the current state and finish, or continue with a genuinely different action."
)
NO_PROGRESS_HISTORY = 9
NO_PROGRESS_STOP_MESSAGE = (
    "Stopped a degenerate tool-call loop. "
    "The same tool calls failed to run in the same way three cycles in a row, "
    "and no tool executed. Your conversation and files are preserved. "
    "Check that the failing tool is enabled in this chat and matches the expected name "
    "and argument schema, then continue with a corrected or different call, or answer directly."
)
FETCH_TIMEOUT_SECONDS = 45
FETCH_WORKER = """
import asyncio
import contextlib
import json
import sys

with contextlib.redirect_stdout(sys.stderr):
    from open_webui.tools.builtin import fetch_url
    arguments = json.load(sys.stdin)
    result = asyncio.run(fetch_url(arguments['url'], __request__=object()))
print(json.dumps(result))
"""


class GuardState(TypedDict):
    """Per-message data owned by the guard within upstream metadata."""

    generation: object
    failures: dict[str, int]
    recent: list[str]
    warned: str | None
    stopped: bool
    stop_message: str | None
    no_progress: NotRequired[list[str]]
    no_progress_seen: NotRequired[int]
    no_progress_output_id: NotRequired[int]


Schema = Mapping[str, object] | bool
Metadata = dict[str, object]
Executor = Callable[[object, Metadata, object, dict[str, object]], Awaitable[object]]


async def bounded_fetch(params: dict[str, str]) -> str | dict[str, str]:
    """Fetch one URL through the sandboxed worker or return a guarded error."""
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            FETCH_WORKER,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return {"error": "fetch_url could not start its worker. Try again later."}
    try:
        stdout, _ = await asyncio.wait_for(
            process.communicate(json.dumps(params).encode()),
            FETCH_TIMEOUT_SECONDS,
        )
        if process.returncode:
            problem = "fetch_url failed while loading the page. Try another source."
            return {"error": problem}
        result = json.loads(stdout)
    except TimeoutError:
        problem = (
            f"fetch_url exceeded its {FETCH_TIMEOUT_SECONDS}-second deadline. "
            "Try another source; do not repeatedly retry this URL."
        )
        return {"error": problem}
    except (ValueError, OSError):
        problem = "fetch_url worker returned an invalid response. Try another source."
        return {"error": problem}
    else:
        if not isinstance(result, str) or not result.strip():
            problem = (
                "fetch_url could not load the page (network error, timeout, or empty response). "
                "Try another source."
            )
            return {"error": problem}
        return result
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        await process.wait()


def validation_problem(params: object, schema: Schema) -> str | None:
    """Summarize the first schema violations, or None when the schema itself is unusable."""
    try:
        errors = list(islice(Draft202012Validator(schema).iter_errors(params), 4))
    except (SchemaError, ValidationError, TypeError, ValueError):
        return None
    if not errors:
        return None
    problems = []
    for error in errors[:4]:
        path = ".".join(str(part) for part in error.absolute_path) or "arguments"
        if error.validator == "required":
            required_fields = cast("list[object]", error.validator_value)
            instance = cast("dict[object, object]", error.instance)
            missing = [str(key) for key in required_fields if key not in instance]
            detail = "missing required fields: " + ", ".join(missing)
        elif error.validator == "type":
            detail = "expected type " + str(error.validator_value)
        else:
            detail = "does not match schema rule " + str(error.validator)
        problems.append(f"{path}: {detail}")
    return "; ".join(problems)


def repeated_period(
    fingerprints: list[str], periods: Iterable[int] = REPEAT_PERIODS, cycles: int = REPEAT_CYCLES
) -> int | None:
    """Return the period when the fingerprint history repeats a fixed cycle."""
    for period in periods:
        need = period * cycles
        if len(fingerprints) >= need and fingerprints[-need:] == fingerprints[-period:] * cycles:
            return period
    return None


def record_failure(metadata: Metadata, name: str, arguments: str, problem: str) -> dict[str, str]:
    """Record one invalid call and produce the guarded failure response."""
    state = guard_state(metadata)
    fingerprint = hashlib.sha256((name + "\n" + arguments).encode()).hexdigest()
    failures = state["failures"]
    if len(failures) >= MAX_TRACKED_FAILURES and fingerprint not in failures:
        failures.pop(next(iter(failures)))
    count = failures.get(fingerprint, 0) + 1
    failures[fingerprint] = count
    state["stopped"] = state["stopped"] or count >= MAX_IDENTICAL_FAILURES
    state["stop_message"] = state.get("stop_message") or (
        STOP_MESSAGE if state["stopped"] else None
    )
    suffix = (
        STOP_MESSAGE
        if state["stopped"]
        else (
            "Correct the arguments using the tool schema before retrying. "
            "Do not inspect screenshots as evidence of an unapplied edit."
        )
    )
    detail = f"Tool validation failed; the operation was not executed. {problem}."
    tally = f"Identical invalid call {count}/{MAX_IDENTICAL_FAILURES}."
    return {"error": f"{detail} {tally} {suffix}"}


def guard_state(metadata: Metadata) -> GuardState:
    """Return the per-message guard state, resetting it for a new generation."""
    generation = metadata.get("message_id") or metadata.get("assistant_message_id")
    state = metadata.get(STATE_KEY)
    if not isinstance(state, dict) or state.get("generation") != generation:
        fresh: GuardState = {
            "generation": generation,
            "failures": {},
            "recent": [],
            "warned": None,
            "stopped": False,
            "stop_message": None,
        }
        metadata[STATE_KEY] = fresh
        return fresh
    return cast("GuardState", state)


def guard_stopped(metadata: Metadata) -> bool:
    """Report whether the guard already stopped this message's terminal calls."""
    return guard_state(metadata)["stopped"]


def guard_stop_message(metadata: Metadata) -> str:
    """Return the review-facing stop message for the current guard state."""
    return guard_state(metadata).get("stop_message") or STOP_MESSAGE


def record_no_progress_round(metadata: Metadata, output: object) -> None:
    """Track rounds whose every tool call failed before execution.

    Calls that resolve_tool_call rejects never reach guarded_execute, so the
    invalid-call and repeat-call guards cannot see them. A round whose every
    function_call_output carries status 'failed' executed no tool at all.
    Repeating the same all-failed round 1-3 times over in a fixed pattern
    means the model cannot make progress; the response is stopped with a
    message explaining what to fix. Any round with a resolving call resets
    the pattern, so honest work is unaffected.
    """
    state = guard_state(metadata)
    if not isinstance(output, list):
        return
    seen = state.get("no_progress_seen") or 0
    if id(output) != state.get("no_progress_output_id"):
        # The loop rebinds output to a fresh list for every generated response.
        seen = 0
        state["no_progress_output_id"] = id(output)
    if seen > len(output):
        seen = 0
    new_items = output[seen:]
    state["no_progress_seen"] = len(output)
    outputs = [
        item
        for item in new_items
        if isinstance(item, dict) and item.get("type") == "function_call_output"
    ]
    if not outputs:
        return
    history = state.setdefault("no_progress", [])
    if not all(item.get("status") == "failed" for item in outputs):
        history.clear()
        return
    calls = {
        item.get("call_id"): item
        for item in new_items
        if isinstance(item, dict) and item.get("type") == "function_call" and item.get("call_id")
    }
    signature = []
    for item in sorted(outputs, key=lambda item: str(item.get("call_id"))):
        call = calls.get(item.get("call_id"), {})
        signature.append((str(call.get("name", "")), repr(item.get("output"))))
    history.append(hashlib.sha256(repr(signature).encode()).hexdigest())
    del history[:-NO_PROGRESS_HISTORY]
    if repeated_period(history):
        state["stopped"] = True
        state["stop_message"] = NO_PROGRESS_STOP_MESSAGE


def backend_validation_problem(result: object) -> str | None:
    """Detect the terminal backend's HTTP 422 argument rejection."""
    value = result
    if isinstance(value, tuple) and value:
        value = value[0]
    if not isinstance(value, dict):
        return None
    error = value.get("error")
    if not isinstance(error, str) or not error.startswith("HTTP error 422:"):
        return None
    return (
        "terminal rejected the arguments with HTTP 422; "
        "recheck required fields and types in its schema"
    )


def parse_terminal_arguments(
    arguments: str, spec_parameters: Schema
) -> tuple[object, str, str | None]:
    """Return (params, canonical, problem) for a raw tool-call argument string."""
    try:
        try:
            params = json.loads(arguments)
        except (ValueError, TypeError):
            params = ast.literal_eval(arguments)
        canonical = json.dumps(params, sort_keys=True, separators=(",", ":"))
    except (ValueError, TypeError, SyntaxError):
        return None, str(arguments), "arguments must be a complete JSON object"
    if not isinstance(params, dict):
        return params, canonical, "arguments must be a JSON object"
    return params, canonical, validation_problem(params, spec_parameters)


def clear_failure_on_success(
    metadata: Metadata, response: tuple[object, ...], fingerprint: str
) -> None:
    """Forget the validation failure once the tool call succeeds."""
    value = response[1]
    if isinstance(value, tuple) and value:
        value = value[0]
    if value is not None and not (isinstance(value, dict) and value.get("error")):
        guard_state(metadata)["failures"].pop(fingerprint, None)


def repeat_guard_response(
    state: GuardState, fingerprint: str, params: object, tool: object, direct: object
) -> tuple[object, dict[str, str], object, str, object] | None:
    """Return the blocked response tuple, or None when the call is not a repeat."""
    recent = state.setdefault("recent", [])
    projected = [*recent[-(REPEAT_HISTORY - 1) :], fingerprint]
    period = repeated_period(projected)
    if period:
        block = hashlib.sha256("\n".join(projected[-period:]).encode()).hexdigest()
        if state.get("warned") == block:
            state["stopped"] = True
            state["stop_message"] = REPEAT_STOP_MESSAGE
            return params, {"error": REPEAT_STOP_MESSAGE}, tool, "terminal", direct
        state["warned"] = block
        return (
            params,
            {"error": REPEAT_WARN_MESSAGE.format(cycles=REPEAT_CYCLES)},
            tool,
            "terminal",
            direct,
        )
    return None


async def execute_guarded(
    function: Executor,
    form_data: object,
    metadata: Metadata,
    event_caller: object,
    tool_call: dict[str, object],
) -> object:
    """Run one tool call under the terminal/fetch guard rules."""
    resolver = function.__globals__.get("resolve_tool_call")
    bypass = bool(resolver is not None and resolver(tool_call, metadata.get("tools", {})))
    call = cast("dict[str, object]", tool_call.get("function", {}))
    name = cast("str", call.get("name", ""))
    tools_all = cast("dict[str, object]", metadata.get("tools", {}))
    tool = cast("dict[str, object]", tools_all.get(name, {}))
    metadata_out: dict[str, object] = {}
    if (
        not bypass
        and name == "fetch_url"
        and tool.get("type") == "builtin"
        and not tool.get("direct")
    ):

        async def fetch(url: str) -> object:
            return await bounded_fetch({"url": url})

        metadata_out = {"tools": {**tools_all, name: {**tool, "callable": fetch}}}
    if bypass or metadata_out or tool.get("type") != "terminal":
        return await function(
            form_data,
            {**metadata, **metadata_out} if metadata_out else metadata,
            event_caller,
            tool_call,
        )
    direct = tool.get("direct", False)
    if guard_stopped(metadata):
        return {}, {"error": guard_stop_message(metadata)}, tool, "terminal", direct
    spec = cast("dict[str, object]", tool.get("spec", {}))
    params, canonical, problem = parse_terminal_arguments(
        cast("str", call.get("arguments", "{}")),
        cast("Schema", spec.get("parameters", {})),
    )
    if problem:
        result = record_failure(metadata, name, canonical, problem)
        return params if isinstance(params, dict) else {}, result, tool, "terminal", direct
    fingerprint = hashlib.sha256((name + "\n" + canonical).encode()).hexdigest()
    state = guard_state(metadata)
    blocked = repeat_guard_response(state, fingerprint, params, tool, direct)
    if blocked is not None:
        return blocked
    # Terminal middleware returns (params, result, tool, type, direct).
    response = cast(
        "tuple[object, ...]", await function(form_data, metadata, event_caller, tool_call)
    )
    problem = backend_validation_problem(response[1])
    if problem:
        return response[0], record_failure(metadata, name, canonical, problem), *response[2:]
    recent = state.setdefault("recent", [])
    state["warned"] = None if fingerprint not in recent else state.get("warned")
    recent.append(fingerprint)
    del recent[:-REPEAT_HISTORY]
    clear_failure_on_success(metadata, response, fingerprint)
    return response


def guarded_execute(function: Executor) -> Executor:
    """Wrap one tool executor with the terminal/fetch guard rules."""

    @functools.wraps(function)
    async def wrapped(
        form_data: object, metadata: Metadata, event_caller: object, tool_call: dict[str, object]
    ) -> object:
        return await execute_guarded(function, form_data, metadata, event_caller, tool_call)

    return wrapped
