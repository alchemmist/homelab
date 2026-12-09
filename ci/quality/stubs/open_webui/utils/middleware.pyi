"""Upstream open_webui.utils.middleware surface used by the rehearsal scripts."""

from collections.abc import Mapping


async def execute_tool_call(
    body: Mapping[str, object],
    metadata: Mapping[str, object],
    tool_server: object,
    tool_call: Mapping[str, object],
) -> tuple[object, object]: ...
def build_terminal_file_tool_result(
    tool_name: str,
    arguments: object,
    result: object,
    tool: object,
    extra: dict[str, object],
) -> object | None: ...
