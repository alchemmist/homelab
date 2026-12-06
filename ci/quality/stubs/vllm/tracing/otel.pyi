from opentelemetry.sdk.trace.export import SpanExporter

__all__ = ["get_span_exporter"]

def get_span_exporter(endpoint: str) -> SpanExporter: ...
