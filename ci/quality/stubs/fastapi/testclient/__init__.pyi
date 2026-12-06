from collections.abc import Mapping
from typing import Self

from fastapi import FastAPI

class TestResponse:
    status_code: int

class TestClient:
    def __init__(self, app: FastAPI, raise_server_exceptions: bool = True) -> None: ...
    def __enter__(self) -> Self: ...
    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None: ...
    def post(
        self,
        path: str,
        json: object = None,
        headers: Mapping[str, str] | None = None,
    ) -> TestResponse: ...
