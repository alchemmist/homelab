"""Minimal typing surface for the official MCP stdio client transport.

check-official-mcp is the only consumer: it opens each configured
server as a process pair and hands the (reader, writer) endpoints to a
client session.
"""

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager

from mcp import StdioServerParameters

def stdio_client(
    params: StdioServerParameters,
) -> AbstractAsyncContextManager[tuple[object, object]]: ...
