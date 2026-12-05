# Typed surface of the watchdog runtime relay module deployed with
# homelab-watchdog on the host (the inspection script inserts its release
# runtime directory into sys.path at runtime); this stub carries the
# reviewed signatures for static analysis only.

from pathlib import Path

AGENT: str
NATIVE: str
ROOT: Path
TCP: list[int]
UDP: list[int]

def boot_id() -> str: ...
def active(unit: str) -> bool: ...

class Controller:
    state: dict[str, object]

    marker: Path
    direct_permit: Path
    permit: Path

    def prerequisites(self) -> None: ...
    def direct_owner(self) -> bool: ...
    def hostport_owner(self) -> bool: ...
    def healthy(self) -> bool: ...
    def cni_gate(self, expected: str) -> None: ...
    def receipt(self, kind: str, *, pid: int) -> None: ...
    def save(self, *, mode: str, failures: int, healthy: bool) -> None: ...
