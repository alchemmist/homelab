"""Upstream open_webui.models.config surface used by the rehearsal scripts."""

from typing import overload


class Config:
    """Upstream persisted configuration store."""

    @staticmethod
    @overload
    async def get(key: str) -> object: ...
    @staticmethod
    @overload
    async def get(key: str, default: str) -> str: ...
