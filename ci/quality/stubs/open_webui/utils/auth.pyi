"""Upstream open_webui.utils.auth surface used by the configuration scripts."""

from datetime import timedelta


def create_token(payload: dict[str, object], expires_delta: timedelta | None = ...) -> str: ...
