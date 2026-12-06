# Typed surface of the watchdog runtime relay module deployed with
# homelab-watchdog on the host (the inspection script inserts its release
# runtime directory into sys.path at runtime); this stub carries the
# reviewed signatures for static analysis only.

import subprocess
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path

class PrecommitWitnessUnavailableError(RuntimeError): ...

def run(
    args: list[str], timeout: int = 25, *, check: bool = True
) -> subprocess.CompletedProcess[str]: ...

AGENT: str
NATIVE: str
ROOT: Path
CONFIG: Path
TCP: list[int]
UDP: list[int]

def boot_id() -> str: ...
def active(unit: str) -> bool: ...

class Controller:
    state: dict[str, object]
    config: dict[str, object]

    marker: Path
    direct_permit: Path
    permit: Path

    def prerequisites(self) -> None: ...
    def direct_owner(self) -> bool: ...
    def hostport_owner(self) -> bool: ...
    def healthy(self) -> bool: ...
    def released(self) -> None: ...
    def activate(self, detail: str) -> None: ...
    def cni_gate(self, expected: str) -> None: ...
    def receipt(self, kind: str, *, pid: int = 0, **extra: object) -> None: ...
    def save(
        self,
        *,
        mode: str = "",
        failures: int = 0,
        healthy: bool = True,
        direct_refusals: int = 0,
        boot_id: str = "",
        **extra: object,
    ) -> None: ...
    def _sandbox_owner(self) -> str: ...
    def _live_direct_identity(self) -> dict[str, object]: ...
    def _held_replacement(self, old: str) -> dict[str, object]: ...
    def _release_direct_workload(self, sid: str) -> None: ...
    def revoke_direct(self) -> None: ...
    def _readmit_direct_workload(
        self,
        old: str,
        locked: Callable[[], None],
        barrier: Callable[[], AbstractContextManager[None]],
        authenticate: Callable[[], None],
        *,
        same_sandbox: bool = False,
    ) -> None: ...
    def _coordinated_return(
        self, handoff: Callable[[subprocess.Popen[bytes]], None]
    ) -> None: ...
def atomic(path: Path, payload: object) -> None: ...
