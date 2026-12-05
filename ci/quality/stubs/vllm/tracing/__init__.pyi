"""vLLM tracing surface exercised by the canaries (vllm v0.31.0)."""

__all__ = ["init_tracer"]

from opentelemetry.trace import Tracer

def init_tracer(
    instrumenting_module_name: str,
    otlp_traces_endpoint: str,
    extra_attributes: dict[str, str] | None = None,
) -> Tracer | None:
    """Init the tracing backend tracer; nothing when no backend is available."""
    ...
