"""Minimal proxy server surface exercised by the homelab canary."""

from collections.abc import Awaitable, Callable

__all__ = ["app", "initialize"]


async def initialize(*, config: "str | dict[str, object]", **kwargs: object) -> None:
    """Start in-process proxy initialization from the given config."""
    ...


app: "Callable[[object, object, object], Awaitable[None]]"
