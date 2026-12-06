# Typed mirror of `mcp.server.mcpserver`, spelled to match the surface the
# credential-free GitHub reader registers: named server construction, an
# identity `tool()` decorator so registered readers stay fully typed, and the
# blocking `run()` entry point.

from collections.abc import Callable
from typing import TypeVar

_F = TypeVar("_F")

__all__ = ["MCPServer"]

class MCPServer:
    def __init__(self, name: str) -> None: ...
    def tool(self) -> Callable[[_F], _F]: ...
    def run(self) -> None: ...
