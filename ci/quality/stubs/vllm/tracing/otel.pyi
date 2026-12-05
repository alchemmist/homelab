"""OpenTelemetry backend internals used by the canaries (vllm v0.31.0)."""

from opentelemetry.sdk.trace.export import SpanExporter

__all__ = ["get_span_exporter"]

def get_span_exporter(endpoint: str) -> SpanExporter:
    """Build the OTLP span exporter selected by the configured protocol."""
    ...
