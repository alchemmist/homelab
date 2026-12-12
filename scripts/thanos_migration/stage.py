"""Stage data only. Caller supplies a conditional GET and a live health gate."""

import concurrent.futures
import fcntl
import hashlib
import math
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping
    from contextlib import AbstractContextManager as ContextManager

CHUNK_BYTES = 128 * 1024
READ_WORKERS = 2
KEY_PATTERN = r"[0-9A-HJKMNP-TV-Z]{26}/(?:index|chunks/[0-9]{6})"
DEFAULT_RATE_BYTES = 2 * 1024**2

INVALID_RATE = "invalid rate"
DATA_KEYS_ONLY = "data keys only"
PAUSED = "paused"
VERSION_CHANGED = "version changed"
OVERSIZE = "oversize"
SHORT_READ = "short read"
STAGING_MISMATCH = "staging mismatch"
EXISTING_FILE_CONFLICT = "existing file conflict"


class Response(Protocol):
    """Staged-body seam: lazily readable bytes plus the reviewed ETag header."""

    headers: "Mapping[str, str]"

    def read(self, amount: int) -> bytes:
        """Stream one reviewed chunk of the staged object."""
        ...


def stage(
    root: "str | Path",
    rows: "Mapping[str, tuple[int, str]]",
    get: "Callable[[str, str], ContextManager[Response]]",
    healthy: "Callable[[], bool]",
    *,
    rate: float = DEFAULT_RATE_BYTES,
) -> "Iterator[tuple[str, int, str, str]]":
    """Stage reviewed rows from the object store while the health gate holds."""
    root = Path(root)
    if not math.isfinite(rate) or rate <= 0:
        raise ValueError(INVALID_RATE)
    pattern = KEY_PATTERN
    if any(not re.fullmatch(pattern, k) for k in rows):
        raise ValueError(DATA_KEYS_ONLY)
    mutex = threading.Lock()
    stop = threading.Event()
    deadline = time.monotonic()

    def gate() -> None:
        """Pause staging as soon as the stop flag or health gate drops."""
        if stop.is_set() or not healthy():
            stop.set()
            raise RuntimeError(PAUSED)

    def one(key: str) -> "tuple[str, int, str, str]":
        """Stage one reviewed row with rate pacing and digest verification."""
        nonlocal deadline
        size, etag = rows[key]
        dest = root / "objects" / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp: Path | None = None
        try:
            gate()
            with get(key, etag) as response:
                if response.headers.get("ETag") != etag:
                    raise ValueError(VERSION_CHANGED)
                sha = hashlib.sha256()
                n = 0
                with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as f:
                    tmp = Path(f.name)
                    while True:
                        gate()
                        chunk = response.read(CHUNK_BYTES)
                        if not chunk:
                            break
                        with mutex:
                            deadline = max(time.monotonic(), deadline) + len(chunk) / rate
                            due = deadline
                        time.sleep(max(0, due - time.monotonic()))
                        n += len(chunk)
                        if n > size:
                            raise ValueError(OVERSIZE)
                        sha.update(chunk)
                        f.write(chunk)
                    f.flush()
                    os.fsync(f.fileno())
            if n != size:
                raise ValueError(SHORT_READ)
            with tmp.open("rb") as f:
                if hashlib.file_digest(f, "sha256").digest() != sha.digest():
                    raise ValueError(STAGING_MISMATCH)
            gate()
            try:
                os.link(tmp, dest)
            except FileExistsError:
                with dest.open("rb") as f:
                    if hashlib.file_digest(f, "sha256").digest() != sha.digest():
                        raise ValueError(EXISTING_FILE_CONFLICT)
            fd = os.open(dest.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            return key, n, etag, sha.hexdigest()
        except BaseException:
            stop.set()
            raise
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)

    with (root / "resume.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with concurrent.futures.ThreadPoolExecutor(READ_WORKERS) as pool:
            yield from pool.map(one, rows)
