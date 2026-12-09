import subprocess
from collections.abc import Callable
from pathlib import Path

CONFIG_PATH: str
STATE_DIR: str


class Watchdog:
    warm_return: Callable[[object], dict[str, object]]
    config: dict[str, object]
    state: Path

    def __init__(self, config: dict[str, object]) -> None: ...
    def coordinated_first_cycle(
        self,
        k: list[str],
        old: dict[str, object],
        lock_pin: tuple[int, int],
        permit_pin: tuple[int, int],
        journal: Path,
        check_recovery: Callable[[], object],
    ) -> dict[str, object]: ...
    def coordinated_return(
        self,
        *,
        workload_transfer: Callable[[subprocess.Popen[bytes]], dict[str, object]] | None = None,
    ) -> dict[str, object]: ...
    def tick(self) -> dict[str, object]: ...
    def verify_database_idle(self, proc: Path = Path("/proc")) -> None: ...
    def _coordinated_writer(
        self,
        workload_transfer: Callable[[subprocess.Popen[bytes]], dict[str, object]] | None,
        *,
        activating: bool,
        first: bool = False,
    ) -> dict[str, object]: ...
