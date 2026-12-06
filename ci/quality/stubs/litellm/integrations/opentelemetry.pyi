from opentelemetry.sdk.trace import TracerProvider

__all__ = ["OpenTelemetry"]

class OpenTelemetryConfig:
    enable_metrics: bool
    enable_events: bool
    capture_message_content: str | bool | None

class OpenTelemetry:
    config: OpenTelemetryConfig
    _tracer_provider: TracerProvider

    def __init__(self, callback_name: str | None = None) -> None: ...
