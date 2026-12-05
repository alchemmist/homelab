from collections.abc import Sequence

from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor

__all__ = ["BatchSpanProcessor", "SimpleSpanProcessor", "SpanExporter"]

class SpanExporter:
    def export(self, spans: Sequence[ReadableSpan]) -> int: ...
    def shutdown(self) -> None: ...
    def force_flush(self, timeout_millis: int = 30000) -> bool: ...

class SimpleSpanProcessor(SpanProcessor):
    def __init__(self, span_exporter: SpanExporter) -> None: ...

class BatchSpanProcessor(SpanProcessor):
    def __init__(
        self,
        span_exporter: SpanExporter,
        max_queue_size: int = 2048,
        schedule_delay_millis: int = 5000,
        max_export_batch_size: int = 512,
        export_timeout_millis: int = 30000,
    ) -> None: ...
