# Typed stubs of the Model Context Protocol surface the OpenHands tools use.
#
# The pinned Canvas image installs the MCP SDK; the quality-gate venv never does.


from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager

class Tool:
    """One advertised tool name."""

    name: str


class ToolCatalog:
    """The bounded list_tools response consumed as a name set."""

    tools: Sequence[Tool]


class CallToolResult:
    """The bounded read result whose error flag is the contract."""

    isError: bool


class StdioServerParameters:
    """Server process endpoints for one stdio transport."""

    def __init__(
        self,
        *,
        command: str,
        args: Sequence[str] = ...,
        cwd: str | None = ...,
        env: Mapping[str, str | None] = ...,
    ) -> None: ...


class ClientSession:
    """The official JSON-RPC client session over a reader/writer pair."""

    def __init__(self, reader: object, writer: object) -> None: ...
    async def __aenter__(self) -> "ClientSession": ...
    async def __aexit__(self, *args: object) -> bool: ...
    async def initialize(self) -> object: ...
    async def list_tools(self) -> ToolCatalog: ...
    async def call_tool(
        self, name: str, arguments: Mapping[str, object] | None = ...
    ) -> CallToolResult: ...
