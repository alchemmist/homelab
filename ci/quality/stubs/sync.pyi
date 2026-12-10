# Typed surface of the sibling n8n operator module (scripts/n8n/sync.py) the
# SPI workflow sync script imports; that directory shadows on sys.path only
# at operator runtime, so the gate resolves this flat stub instead.

from pathlib import Path
from typing import Protocol

BASE: Path
CONFIG: Path


class _Response(Protocol):
    def __enter__(self) -> object: ...
    def __exit__(self, *args: object) -> object: ...


def api(method: str, path: str, body: object | None = ...) -> dict[str, object]: ...

def render_workflow(
    template: dict[str, object],
    creds: dict[str, object],
    calendar: dict[str, object],
) -> dict[str, object]: ...
