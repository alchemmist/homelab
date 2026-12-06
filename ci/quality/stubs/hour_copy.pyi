# Typed surface of the thanos hour_copy module deployed with the warm-seed
# containers (each container mounts `charts/thanos/files/hour_copy.py` as
# `/scripts/hour_copy.py`, and the staging script inserts that directory into
# sys.path at runtime); this stub carries the reviewed signatures for static
# analysis only.

from typing import Protocol

class _Sink(Protocol):
    def write(self, data: bytes) -> object: ...

class Bucket:
    def __init__(self, cfg: object) -> None: ...
    def listing(self, prefix: str = "", *, groups: bool = False) -> dict[str, int]: ...
    def read(
        self,
        key: str = "",
        query: dict[str, str] | None = None,
        *,
        sink: _Sink | None = None,
        method: str = "GET",
        absent: bool = False,
        payload: bytes | None = None,
    ) -> tuple[int, str] | None: ...
