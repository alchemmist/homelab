from collections.abc import Sequence
from typing import override

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter

__all__ = ["InMemorySpanExporter"]

class InMemorySpanExporter(SpanExporter):
    @override
    def export(self, spans: Sequence[ReadableSpan]) -> int: ...
    @override
    def shutdown(self) -> None: ...
    def get_finished_spans(self) -> list[ReadableSpan]: ...
    def clear(self) -> None: ...
