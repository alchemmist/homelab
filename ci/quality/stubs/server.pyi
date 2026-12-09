import subprocess
from collections.abc import Callable
from pathlib import Path

CONFIG_PATH: str


class Watchdog:
    warm_return: Callable[[object], dict[str, object]]

    def __init__(self, config: dict[str, object]) -> None: ...
    def coordinated_return(
        self,
        *,
        workload_transfer: Callable[[subprocess.Popen[bytes]], dict[str, object]] | None = None,
    ) -> dict[str, object]: ...
    def tick(self) -> dict[str, object]: ...
    def verify_database_idle(self, proc: Path = Path("/proc")) -> None: ...
