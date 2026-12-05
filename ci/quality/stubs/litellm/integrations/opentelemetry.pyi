"""OpenTelemetry callback handler surface used by the canaries."""

from opentelemetry.sdk.trace import TracerProvider

__all__ = ["OpenTelemetry"]


class OpenTelemetryConfig:
    """Feature flags sampled at handler init from environment/settings."""

    enable_metrics: bool
    enable_events: bool
    capture_message_content: str | bool | None


class OpenTelemetry:
    """LiteLLM's native OpenTelemetry callback handler."""

    config: OpenTelemetryConfig
    _tracer_provider: TracerProvider

    def __init__(self, callback_name: str | None = None) -> None:
        """Initialize tracing, metrics and events per its config."""
        ...
