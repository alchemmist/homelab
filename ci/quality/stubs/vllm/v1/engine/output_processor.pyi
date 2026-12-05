"""OutputProcessor request-tracing surface (vllm v0.31.0)."""

__all__ = ["OutputProcessor"]

class OutputProcessor:
    def __init__(self, *args: object, **kwargs: object) -> None: ...
    def do_tracing(
        self,
        engine_core_output: object,
        req_state: object,
        iteration_stats: object,
    ) -> None:
        """Trace one finished request via instrument_manual("llm_request")."""
        ...
