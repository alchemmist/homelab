from collections.abc import Mapping, Sequence
from typing import override

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.util.instrumentation import InstrumentationScope
from opentelemetry.trace import Link, SpanContext, SpanKind
from opentelemetry.trace import Span as ApiSpan
from opentelemetry.trace import Status as ApiStatus
from opentelemetry.trace import TracerProvider as ApiTracerProvider

__all__ = [
    "Event",
    "ReadableSpan",
    "SpanProcessor",
    "Status",
    "TracerProvider",
]

class Event:
    def __init__(
        self,
        name: str,
        attributes: Mapping[str, object] | None = None,
        timestamp: int | None = None,
    ) -> None: ...
    @property
    def name(self) -> str: ...
    @property
    def timestamp(self) -> int: ...
    @property
    def attributes(self) -> Mapping[str, object]: ...

class ReadableSpan:
    def __init__(
        self,
        name: str,
        context: SpanContext | None = None,
        parent: SpanContext | None = None,
        resource: Resource | None = None,
        attributes: Mapping[str, object] | None = None,
        events: Sequence[Event] = (),
        links: Sequence[Link] = (),
        kind: SpanKind = ...,
        status: Status | None = None,
        start_time: int | None = None,
        end_time: int | None = None,
        instrumentation_scope: InstrumentationScope | None = None,
    ) -> None: ...
    @property
    def name(self) -> str: ...
    @property
    def context(self) -> SpanContext: ...
    @property
    def parent(self) -> SpanContext | None: ...
    @property
    def resource(self) -> Resource: ...
    @property
    def attributes(self) -> Mapping[str, object]: ...
    @property
    def events(self) -> Sequence[Event]: ...
    @property
    def links(self) -> Sequence[Link]: ...
    @property
    def kind(self) -> SpanKind: ...
    @property
    def status(self) -> ApiStatus: ...
    @property
    def start_time(self) -> int: ...
    @property
    def end_time(self) -> int: ...
    @property
    def instrumentation_scope(self) -> InstrumentationScope | None: ...
    def to_json(self, indent: int | None = None) -> str: ...

class SpanProcessor:
    def on_start(self, span: ApiSpan, parent_context: object | None = None) -> None: ...
    def on_end(self, span: ReadableSpan) -> None: ...
    def shutdown(self) -> None: ...
    def force_flush(self, timeout_millis: int = 30000) -> bool: ...

class TracerProvider(ApiTracerProvider):
    def __init__(self, resource: Resource | None = None) -> None: ...
    @override
    def add_span_processor(self, span_processor: object) -> None: ...
    @override
    def force_flush(self, timeout_millis: int = 30000) -> bool: ...
    @override
    def shutdown(self) -> None: ...

Status = ApiStatus
