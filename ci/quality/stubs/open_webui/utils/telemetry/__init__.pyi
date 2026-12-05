# Typed stubs of the open_webui telemetry surface the canaries exercise.
#
# The pinned runtime images install the open-webui application; the gate venv
# never does. Only the natively invoked surface is mirrored in the reviewed
# stub shape used for the PIL/boto3/psycopg/opentelemetry stubs.

from collections.abc import Mapping, Sequence

__all__ = ["HttpOTLPSpanExporter", "instrumentors"]

class RequestsSession:
    headers: Mapping[str, str]

class HttpOTLPSpanExporter:
    def __init__(self, *args: object, **kwargs: object) -> None: ...
    _session: RequestsSession

class BaseInstrumentor:
    def instrument(self, **kwargs: object) -> None: ...
    def uninstrument(self, **kwargs: object) -> None: ...
    is_instrumented_by_opentelemetry: bool

class RequestsInstrumentor(BaseInstrumentor): ...
class HTTPXClientInstrumentor(BaseInstrumentor): ...
class AioHttpClientInstrumentor(BaseInstrumentor): ...
class RedisInstrumentor(BaseInstrumentor): ...
class SQLAlchemyInstrumentor(BaseInstrumentor): ...
class SystemMetricsInstrumentor(BaseInstrumentor): ...
class LoggingInstrumentor(BaseInstrumentor): ...

class FastAPIInstrumentor(BaseInstrumentor):
    @classmethod
    def instrument_app(
        cls,
        app: object,
        http_capture_headers_server_request: Sequence[str],
        http_capture_headers_server_response: Sequence[str],
        **kwargs: object,
    ) -> None: ...
    @classmethod
    def uninstrument_app(cls, app: object) -> None: ...

class Instrumentor:
    _homelab_http_only_profile: bool
    def __init__(self, *args: object, **kwargs: object) -> None: ...
    app: object
    instrumentors: list[object]
    def _instrument(self, **kwargs: object) -> None: ...
    def _uninstrument(self, **kwargs: object) -> None: ...

class _Instrumentors:
    RequestsInstrumentor: type[RequestsInstrumentor]
    HTTPXClientInstrumentor: type[HTTPXClientInstrumentor]
    AioHttpClientInstrumentor: type[AioHttpClientInstrumentor]
    RedisInstrumentor: type[RedisInstrumentor]
    SQLAlchemyInstrumentor: type[SQLAlchemyInstrumentor]
    SystemMetricsInstrumentor: type[SystemMetricsInstrumentor]
    LoggingInstrumentor: type[LoggingInstrumentor]
    FastAPIInstrumentor: type[FastAPIInstrumentor]
    Instrumentor: type[Instrumentor]

instrumentors = _Instrumentors()
