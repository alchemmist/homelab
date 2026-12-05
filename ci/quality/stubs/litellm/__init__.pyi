"""Minimal LiteLLM surface exercised by the homelab canaries."""

__all__ = ["callbacks", "completion", "set_verbose", "turn_off_message_logging"]

callbacks: list[object]
set_verbose: bool
turn_off_message_logging: bool


def completion(
    model: str,
    messages: list[dict[str, str]],
    *,
    mock_response: str | None = None,
    api_key: str | None = None,
    metadata: dict[str, object] | None = None,
) -> object:
    """Route one completion request through the configured providers."""
    ...
