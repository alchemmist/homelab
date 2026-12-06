# Typed stubs of the fastapi response classes the wiki OIDC routes exercise.

from collections.abc import Mapping

class RedirectResponse:
    def __init__(
        self,
        url: str,
        status_code: int = ...,
        headers: Mapping[str, str] | None = ...,
    ) -> None: ...
    headers: dict[str, str]
    def set_cookie(
        self,
        key: str,
        value: str = ...,
        max_age: int = ...,
        httponly: bool = ...,
        secure: bool = ...,
        samesite: str = ...,
        path: str = ...,
    ) -> None: ...
