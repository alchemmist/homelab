from opentelemetry.sdk.trace.export import SpanExporter

class OTLPSpanExporter(SpanExporter):
    def __init__(
        self,
        endpoint: str | None = None,
        headers: str | None = None,
        timeout: int | None = None,
        certificate_file: str | None = None,
    ) -> None: ...
