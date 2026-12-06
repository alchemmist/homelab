"""Typed surface of the analysis-only top-level import of `graph_contract.py`."""

from collections.abc import Iterable, Mapping

MAX_GRAPHS: int
MAX_ANNOTATION_BYTES: int
MAX_PNG_BYTES: int
MAX_WINDOW_SECONDS: int
MAX_TITLE_CHARS: int
MAX_VARIABLES: int
MAX_TIMESTAMP_CHARS: int
MAX_BINDING_CHARS: int


class GraphError(ValueError):
    code: str

    def __init__(self, code: str = ...) -> None: ...


def _object(pairs: Iterable[tuple[str, object]]) -> dict[str, object]: ...
def _int(value: object, low: int, high: int) -> int: ...
def _text(value: object, maximum: int) -> str: ...
def canonical(value: object) -> str: ...
def parse_annotation(raw: object) -> list[dict[str, object]]: ...
def validate_graph(graph: object) -> dict[str, object]: ...
def timestamp_ms(value: object) -> int: ...


def resolve(
    graph: object,
    labels: object,
    *,
    starts_at: object,
    observed_at: object,
    **options: object,
) -> dict[str, object]: ...


def render_path(request: Mapping[str, object]) -> str: ...
def validate_png(data: object) -> dict[str, object]: ...
