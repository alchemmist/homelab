"""Stage data only. Caller supplies a conditional GET and a live health gate."""
import concurrent.futures
import fcntl
import hashlib
import os
import re
import tempfile
import threading
import time
from pathlib import Path


def stage(root, rows, get, healthy, rate=2 * 1024**2):
    root = Path(root)
    if rate <= 0:
        raise ValueError("invalid rate")
    pattern = r"[0-9A-HJKMNP-TV-Z]{26}/(?:index|chunks/[0-9]{6})"
    if any(not re.fullmatch(pattern, k) for k in rows):
        raise ValueError("data keys only")
    mutex = threading.Lock()
    stop = threading.Event()
    deadline = time.monotonic()

    def gate():
        if stop.is_set() or not healthy():
            stop.set()
            raise RuntimeError("paused")

    def one(key):
        nonlocal deadline
        size, etag = rows[key]
        dest = root / "objects" / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = None
        try:
            gate()
            with get(key, etag) as response:
                if response.headers.get("ETag") != etag:
                    raise ValueError("version changed")
                sha = hashlib.sha256()
                n = 0
                with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as f:
                    tmp = Path(f.name)
                    while True:
                        gate()
                        chunk = response.read(128 * 1024)
                        if not chunk:
                            break
                        with mutex:
                            deadline = max(time.monotonic(), deadline) + len(chunk) / rate
                            due = deadline
                        time.sleep(max(0, due - time.monotonic()))
                        n += len(chunk)
                        if n > size:
                            raise ValueError("oversize")
                        sha.update(chunk)
                        f.write(chunk)
                    f.flush()
                    os.fsync(f.fileno())
            if n != size:
                raise ValueError("short read")
            with tmp.open("rb") as f:
                if hashlib.file_digest(f, "sha256").digest() != sha.digest():
                    raise ValueError("staging mismatch")
            gate()
            try:
                os.link(tmp, dest)
            except FileExistsError:
                with dest.open("rb") as f:
                    if hashlib.file_digest(f, "sha256").digest() != sha.digest():
                        raise ValueError("existing file conflict")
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
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            yield from pool.map(one, rows)
