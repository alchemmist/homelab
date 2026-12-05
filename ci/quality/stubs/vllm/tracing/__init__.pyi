from collections.abc import Callable
from typing import TypeVar

__all__ = ["init_tracer", "instrument"]

from opentelemetry.trace import Tracer

_F = TypeVar("_F", bound=Callable[[], object])

def init_tracer(
    instrumenting_module_name: str,
    otlp_traces_endpoint: str,
    extra_attributes: dict[str, str] | None = None,
) -> Tracer | None: ...
def instrument(*, span_name: str | None = None, **kwargs: object) -> Callable[[_F], _F]: ...
