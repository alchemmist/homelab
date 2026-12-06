from collections.abc import Callable

class Watchdog:
    warm_return: Callable[[object], dict[str, object]]

    def __init__(self, config: dict[str, object]) -> None: ...
    def coordinated_return(self) -> dict[str, object]: ...
