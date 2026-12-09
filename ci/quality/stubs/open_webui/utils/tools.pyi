"""Upstream open_webui.utils.tools surface used by the rehearsal scripts."""

from collections.abc import Mapping
from typing import overload


class Config:
    """Upstream persisted configuration store."""

    @staticmethod
    @overload
    async def get(key: str) -> object: ...
    @staticmethod
    @overload
    async def get(key: str, default: list[dict[str, str]]) -> list[dict[str, str]]: ...
    @staticmethod
    @overload
    async def get(key: str, default: str) -> str: ...


def clean_openai_tool_schema(spec: dict[str, object]) -> object: ...
async def execute_tool_server(
    *,
    url: object,
    headers: Mapping[str, str],
    cookies: Mapping[str, str],
    name: str,
    params: Mapping[str, object],
    server_data: object,
) -> object: ...
def get_terminal_server_url(connection: Mapping[str, object]) -> str: ...
async def get_tool_servers_data(
    configs: list[object],
) -> list[dict[str, list[dict[str, object]]]]: ...
