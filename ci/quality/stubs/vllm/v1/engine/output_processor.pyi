__all__ = ["OutputProcessor"]

class OutputProcessor:
    def __init__(self, *args: object, **kwargs: object) -> None: ...
    def do_tracing(
        self,
        engine_core_output: object,
        req_state: object,
        iteration_stats: object,
    ) -> None: ...
