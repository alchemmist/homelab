"""Stage data only. Caller supplies a conditional GET and a live health gate."""

import concurrent.futures
import fcntl
import hashlib
import itertools
import math
import os
import re
import tempfile
import threading
import time
from collections import deque
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from .receipt import persist, verified_digest

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping
    from contextlib import AbstractContextManager as ContextManager
    from typing import IO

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


class _SourceReadTimeout(TimeoutError):
    """Only a timed out body read may restart the pinned download."""


class Response(Protocol):
    """Staged-body seam: lazily readable bytes plus the reviewed ETag header."""

    headers: "Mapping[str, str]"

    def read(self, amount: int) -> bytes:
        """Stream one reviewed chunk of the staged object."""
        ...


def _copy(
    response: Response,
    target: "IO[bytes]",
    size: int,
    gate: "Callable[[], None]",
    pace: "Callable[[int], None]",
) -> tuple[int, bytes]:
    """Copy a bounded stream while pacing and rechecking the shared health gate."""
    sha = hashlib.sha256()
    n = 0
    while True:
        gate()
        try:
            chunk = response.read(CHUNK_BYTES)
        except TimeoutError as exc:
            raise _SourceReadTimeout from exc
        if not chunk:
            break
        pace(len(chunk))
        n += len(chunk)
        if n > size:
            raise ValueError(OVERSIZE)
        sha.update(chunk)
        target.write(chunk)
    return n, sha.digest()


def _publish(tmp: Path, dest: Path, digest: bytes, gate: "Callable[[], None]") -> None:
    """Verify staged bytes and an existing destination before syncing the directory."""
    with tmp.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").digest() != digest:
            raise ValueError(STAGING_MISMATCH)
    gate()
    try:
        os.link(tmp, dest)
    except FileExistsError as exc:
        with dest.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").digest() != digest:
                raise ValueError(EXISTING_FILE_CONFLICT) from exc
    fd = os.open(dest.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _validate_inputs(rows: "Mapping[str, tuple[int, str]]", rate: float) -> None:
    """Reject unsafe object paths or unusable pacing before taking the staging lock."""
    if not math.isfinite(rate) or rate <= 0:
        raise ValueError(INVALID_RATE)
    if any(not re.fullmatch(KEY_PATTERN, k) for k in rows):
        raise ValueError(DATA_KEYS_ONLY)


def stage(
    root: "str | Path",
    rows: "Mapping[str, tuple[int, str]]",
    get: "Callable[[str, str], ContextManager[Response]]",
    healthy: "Callable[[], bool]",
    *,
    rate: float = DEFAULT_RATE_BYTES,
) -> "Generator[tuple[str, int, str, str]]":
    """Stage reviewed rows from the object store while the health gate holds."""
    root = Path(root)
    _validate_inputs(rows, rate)
    mutex = threading.Lock()
    stop = threading.Event()
    deadline = time.monotonic()

    def gate() -> None:
        """Pause staging as soon as the stop flag or health gate drops."""
        if stop.is_set() or not healthy():
            stop.set()
            raise RuntimeError(PAUSED)

    def pace(length: int) -> None:
        """Reserve a shared read interval before sleeping outside the mutex."""
        nonlocal deadline
        with mutex:
            deadline = max(time.monotonic(), deadline) + length / rate
            due = deadline
        time.sleep(max(0, due - time.monotonic()))

    def transfer(key: str, cleanup: ExitStack) -> tuple[str, int, str, str]:
        """Stream one pinned version and verify it before publishing."""
        size, etag = rows[key]
        dest = root / "objects" / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        gate()
        with get(key, etag) as response:
            if response.headers.get("ETag") != etag:
                raise ValueError(VERSION_CHANGED)
            with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as f:
                tmp = Path(f.name)
                cleanup.callback(tmp.unlink, missing_ok=True)
                n, digest = _copy(response, f.file, size, gate, pace)
                f.flush()
                os.fsync(f.fileno())
        if n != size:
            raise ValueError(SHORT_READ)
        _publish(tmp, dest, digest, gate)
        return key, n, etag, digest.hex()

    def resume(key: str) -> tuple[str, int, str, str]:
        """Retry at most twice, releasing every partial file before backoff."""
        gate()
        size, etag = rows[key]
        digest = verified_digest(
            evidence, root / "objects" / key, key, size, etag, gate
        )
        if digest is not None:
            return key, size, etag, digest
        delays = iter((1, 2))
        while True:
            try:
                with ExitStack() as cleanup:
                    row = transfer(key, cleanup)
            except _SourceReadTimeout:
                delay = next(delays, None)
                if delay is None:
                    raise
                gate()
                time.sleep(delay)
                continue
            gate()
            persist(evidence, row)
            return row

    def one(key: str) -> tuple[str, int, str, str]:
        """Signal sibling workers on failure."""
        try:
            return resume(key)
        except BaseException:
            stop.set()
            raise

    with (root / "resume.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        evidence = root / "staging-evidence"
        evidence.mkdir(mode=0o700, exist_ok=True)
        with concurrent.futures.ThreadPoolExecutor(READ_WORKERS) as pool:
            keys = iter(rows)
            pending = deque(
                pool.submit(one, key) for key in itertools.islice(keys, READ_WORKERS)
            )
            try:
                while pending:
                    yield pending.popleft().result()
                    if not stop.is_set() and (key := next(keys, None)) is not None:
                        pending.append(pool.submit(one, key))
            finally:
                stop.set()
                for future in pending:
                    future.cancel()
