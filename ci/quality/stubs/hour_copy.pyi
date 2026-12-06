# Typed surface of the thanos hour_copy module deployed with the warm-seed
# containers (each container mounts `charts/thanos/files/hour_copy.py` as
# `/scripts/hour_copy.py`, and the seed scripts insert that directory into
# sys.path at runtime); this stub carries the reviewed signatures for static
# analysis only.

import re
from pathlib import Path
from typing import Protocol, overload

type Digest = tuple[int, str]

ULID: re.Pattern[str]
HOUR: int

class _Sink(Protocol):
    def write(self, data: bytes) -> object: ...

class Bucket:
    def __init__(self, cfg: object) -> None: ...
    def listing(self, prefix: str = "", *, groups: bool = False) -> dict[str, int]: ...
    @overload
    def read(
        self,
        key: str = "",
        query: dict[str, str] | None = None,
        *,
        sink: None = None,
        method: str = "GET",
        absent: bool = False,
        payload: bytes | None = None,
    ) -> bytes | None: ...
    @overload
    def read(
        self,
        key: str = "",
        query: dict[str, str] | None = None,
        *,
        sink: _Sink,
        method: str = "GET",
        absent: bool = False,
        payload: bytes | None = None,
    ) -> Digest | None: ...

def objstore_config(raw: object) -> dict[str, object]: ...
def run(bucket: Bucket, dest: Path) -> set[str]: ...
