# Typed stubs of the fastapi surface the canaries exercise.
#
# The pinned runtime images install FastAPI; the gate venv never does.

from collections.abc import Callable, Sequence

__all__ = ["FastAPI", "HTTPException", "Request"]

class _FastAPIHTTPError(Exception):
    def __init__(self, status_code: int, detail: str | None = None) -> None: ...

# Mirror of the vendor-spelled `fastapi.HTTPException`.
HTTPException = _FastAPIHTTPError

class Request:
    async def json(self) -> object: ...

class FastAPI:
    def add_api_route(
        self,
        path: str,
        endpoint: Callable[[Request], object],
        methods: Sequence[str],
    ) -> None: ...
