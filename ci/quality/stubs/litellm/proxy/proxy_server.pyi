from collections.abc import Awaitable, Callable

__all__ = ["app", "initialize"]

async def initialize(*, config: str | dict[str, object], **kwargs: object) -> None: ...

app: Callable[[object, object, object], Awaitable[None]]
