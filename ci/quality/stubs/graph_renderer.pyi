"""Typed surface of the analysis-only top-level import of `graph_renderer.py`."""

from collections.abc import Callable, Mapping

MAX_REQUEST_BYTES: int


class Renderer:
    def __init__(
        self,
        token: str,
        policy: dict[str, list[str]],
        transport: object = ...,
        clock: Callable[[], float] = ...,
        cache_bytes: int = ...,
    ) -> None: ...

    def render(
        self, request: Mapping[str, object], *, caller: str, seconds: float
    ) -> tuple[bytes, str]: ...
