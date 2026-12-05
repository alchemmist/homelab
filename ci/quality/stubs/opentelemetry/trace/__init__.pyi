from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from enum import Enum
from typing import Self

from opentelemetry.context import Context
from opentelemetry.trace.status import Status
from opentelemetry.trace.status import StatusCode as StatusCode

__all__ = [
    "Link",
    "ProxyTracerProvider",
    "Span",
    "SpanContext",
    "SpanKind",
    "Status",
    "StatusCode",
    "TraceFlags",
    "TraceState",
    "Tracer",
    "TracerProvider",
    "get_tracer",
    "get_tracer_provider",
    "set_tracer_provider",
]

class SpanKind(Enum):
    INTERNAL = 0
    SERVER = 1
    CLIENT = 2
    PRODUCER = 3
    CONSUMER = 4

class TraceFlags(int):
    DEFAULT: int
    SAMPLED: int

    def __new__(cls, flags: int = 0) -> Self: ...

class TraceState: ...

class SpanContext:
    def __init__(
        self,
        trace_id: int,
        span_id: int,
        is_remote: bool,
        trace_flags: int = ...,
        trace_state: TraceState | None = None,
    ) -> None: ...
    @property
    def is_valid(self) -> bool: ...
    @property
    def trace_id(self) -> int: ...
    @property
    def span_id(self) -> int: ...
    @property
    def is_remote(self) -> bool: ...
    @property
    def trace_flags(self) -> int: ...

class Link:
    def __init__(
        self,
        context: SpanContext,
        attributes: Mapping[str, object] | None = None,
    ) -> None: ...
    @property
    def context(self) -> SpanContext: ...
    @property
    def attributes(self) -> Mapping[str, object]: ...

class Span:
    def end(self, end_time: int | None = None) -> None: ...
    def get_span_context(self) -> SpanContext: ...
    def set_attributes(self, attributes: Mapping[str, object]) -> None: ...
    def set_attribute(self, key: str, value: object) -> None: ...
    def add_event(
        self,
        name: str,
        attributes: Mapping[str, object] | None = None,
        timestamp: int | None = None,
    ) -> None: ...
    def update_name(self, name: str) -> None: ...
    def is_recording(self) -> bool: ...
    def record_exception(
        self,
        exception: BaseException,
        attributes: Mapping[str, object] | None = None,
        timestamp: int | None = None,
        escaped: bool = False,
    ) -> None: ...
    def set_status(self, status: Status) -> None: ...

class NonRecordingSpan(Span): ...

class Tracer:
    def start_as_current_span(
        self,
        name: str,
        context: Context | None = None,
        kind: SpanKind = ...,
        attributes: Mapping[str, object] | None = None,
        links: Sequence[Link] | None = None,
        start_time: int | None = None,
        record_exception: bool = True,
        set_status_on_exception: bool = True,
    ) -> AbstractContextManager[Span]: ...
    def start_span(
        self,
        name: str,
        context: Context | None = None,
        kind: SpanKind = ...,
        attributes: Mapping[str, object] | None = None,
        links: Sequence[Link] | None = None,
        start_time: int | None = None,
        record_exception: bool = True,
        set_status_on_exception: bool = True,
    ) -> Span: ...

class ProxyTracerProvider(TracerProvider): ...

class TracerProvider:
    def get_tracer(
        self,
        instrumenting_module_name: str,
        instrumenting_library_version: str | None = None,
    ) -> Tracer: ...
    def add_span_processor(self, span_processor: object) -> None: ...
    def force_flush(self, timeout_millis: int = 30000) -> bool: ...
    def shutdown(self) -> None: ...

INVALID_SPAN_CONTEXT: SpanContext
INVALID_SPAN: Span

def get_tracer(
    instrumenting_module_name: str,
    instrumenting_library_version: str | None = None,
    tracer_provider: TracerProvider | None = None,
) -> Tracer: ...
def get_tracer_provider() -> TracerProvider: ...
def set_tracer_provider(provider: TracerProvider) -> None: ...
