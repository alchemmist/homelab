# Typed stubs of the fastapi surface the canaries exercise.
#
# The pinned runtime images install FastAPI; the gate venv never does.

from collections.abc import Callable, Sequence
from typing import TypeVar

_F = TypeVar("_F")

__all__ = ["FastAPI", "HTTPException", "Request"]

class _FastAPIHTTPError(Exception):
    def __init__(self, status_code: int, detail: str | None = None) -> None: ...

# Mirror of the vendor-spelled `fastapi.HTTPException`.
HTTPException = _FastAPIHTTPError

class Request:
    # Session state is attached by starlette's SessionMiddleware at runtime.
    session: dict[str, object]

    async def json(self) -> object: ...

class FastAPI:
    def add_api_route(
        self,
        path: str,
        endpoint: Callable[[Request], object],
        methods: Sequence[str],
    ) -> None: ...
    def get(self, path: str) -> Callable[[_F], _F]: ...
    def add_middleware(self, middleware: object, **kwargs: object) -> None: ...
