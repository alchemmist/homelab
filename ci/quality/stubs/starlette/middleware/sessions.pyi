# Typed surface of starlette's session middleware used by the wiki OIDC mount.

class SessionMiddleware:
    def __init__(
        self,
        app: object,
        *,
        secret_key: str,
        session_cookie: str = ...,
        max_age: int = ...,
        same_site: str = ...,
        https_only: bool = ...,
        path: str = ...,
    ) -> None: ...
