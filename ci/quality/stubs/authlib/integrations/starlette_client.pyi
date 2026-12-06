# Typed surface of the authlib Starlette client the wiki OIDC routes exercise:
# the pinned runtime image installs authlib, the gate venv never does.

from fastapi.responses import RedirectResponse

class OAuth:
    def register(self, name: str, **kwargs: object) -> AsyncOAuthClient: ...

class AsyncOAuthClient:
    async def authorize_redirect(
        self, request: object, redirect_uri: str
    ) -> RedirectResponse: ...
    async def authorize_access_token(self, request: object) -> dict[str, object]: ...
