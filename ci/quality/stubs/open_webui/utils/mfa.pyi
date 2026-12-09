"""Upstream open_webui.utils.mfa surface used by the configuration scripts."""

from typing import Protocol


class Mfa(Protocol):
    """Upstream MFA record of an administrator account."""

    secret: str


class AuthSession(Protocol):
    """Upstream authenticated-admin record returned by get_auth."""

    mfa: Mfa | None
    session_stamp: str


async def get_auth(user_id: str) -> AuthSession: ...
async def get_mfa_config() -> object: ...
def is_mfa_required(auth_method: str, mfa_config: object) -> bool: ...
