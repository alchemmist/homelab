#!/usr/bin/env python3
"""Private CLI-only online backup. Failed/truncated stdout MUST be deleted.

POSIX main-thread deadline assumes normally interruptible OS I/O; no guarantee
is possible for uninterruptible kernel I/O. Never invoke in HTTP worker threads.
"""

import argparse
import os
import pathlib
import signal
import sqlite3
import sys
import tempfile
import time
from collections.abc import Callable
from typing import NamedTuple, cast


class _BackupContext(NamedTuple):
    """Mutable resource slots and prior signal state for deadline teardown."""

    fd: int | None
    path: str | None
    dst: sqlite3.Connection | None
    src: sqlite3.Connection | None
    old_handler: signal.Handlers
    old_timer: tuple[float, float]
    start: float


def _open_connections(
    source: str, path: str, deadline_seconds: float
) -> tuple[sqlite3.Connection, sqlite3.Connection]:
    """Open the read-only source and private destination under blocked SIGALRM."""
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})
    try:
        src = sqlite3.connect(
            "file:" + source + "?mode=ro", uri=True, timeout=min(0.05, deadline_seconds)
        )
        dst = sqlite3.connect(path, timeout=min(0.05, deadline_seconds))
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
    return src, dst


def _emit_backup(path: str, max_bytes: int, check: Callable[[], None]) -> None:
    """Stream the verified private backup to stdout in bounded deadline chunks."""
    if pathlib.Path(path).stat().st_size > max_bytes:
        msg = "backup size exceeded"
        raise RuntimeError(msg)
    with pathlib.Path(path).open("rb") as f:
        while True:
            check()
            chunk = f.read(64 * 1024)
            if not chunk:
                break
            sys.stdout.buffer.write(chunk)
    sys.stdout.buffer.flush()
    check()


def _close_resources(context: _BackupContext) -> list[BaseException]:
    """Close any open connections and the staging descriptor."""
    errors: list[BaseException] = []
    for conn in (context.dst, context.src):
        try:
            if conn is not None:
                conn.close()
        except (sqlite3.Error, OSError) as exc:
            errors.append(exc)
    if context.fd is not None:
        try:
            os.close(context.fd)
        except OSError as exc:
            errors.append(exc)
    return errors


def _unlink_output(path: str | None) -> list[BaseException]:
    """Unlink the failed backup output and its SQLite sidecar files."""
    errors: list[BaseException] = []
    if not path:
        return errors
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            pathlib.Path(path + suffix).unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            errors.append(exc)
    return errors


def _restore_alarm(mask: set[int | signal.Signals], context: _BackupContext) -> None:
    """Drain the one-shot alarm, then restore the prior handler and timer."""
    if signal.SIGALRM in signal.sigpending():
        signal.sigwait({signal.SIGALRM})
    signal.signal(signal.SIGALRM, context.old_handler)
    if context.old_timer[0]:
        signal.setitimer(
            signal.ITIMER_REAL,
            max(0.000001, context.old_timer[0] - (time.monotonic() - context.start)),
            context.old_timer[1],
        )
    signal.pthread_sigmask(signal.SIG_SETMASK, mask)


def _progress_guard(
    check: Callable[[], None], page_size: int, max_bytes: int
) -> Callable[[int, int, int], None]:
    """Return the deadline- and size-enforcing progress callback."""

    def progress(_status: int, _remaining: int, total: int) -> None:
        check()
        if total * page_size > max_bytes:
            msg = "backup size exceeded"
            raise RuntimeError(msg)

    return progress


def _alarm_expired(*_args: object) -> None:
    """Fire the one-shot SIGALRM as a hard deadline."""
    signal.setitimer(signal.ITIMER_REAL, 0)
    msg = "backup deadline exceeded"
    raise TimeoutError(msg)


def _deadline_check(start: float, deadline_seconds: float) -> Callable[[], None]:
    """Return the periodic watchdog used across streaming boundaries."""

    def check() -> None:
        if time.monotonic() - start >= deadline_seconds:
            _alarm_expired()

    return check


def backup(
    source: str,
    directory: str,
    max_bytes: int = 512 * 1024 * 1024,
    deadline_seconds: float = 60,
) -> None:
    """Stream a consistent SQLite backup to stdout within size and time bounds.

    Return and assignment boundaries are blocked until ownership is
    recorded, cleanup paths run independently and are never retried
    or re-armed, and a pending one-shot alarm is drained before the
    default handler is restored.
    """
    if os.environ.get("SPI_POSTGRES_URL"):
        msg = "SQLite is not the active SPI database"
        raise ValueError(msg)
    if deadline_seconds <= 0 or max_bytes <= 0:
        msg = "invalid bounds"
        raise ValueError(msg)
    start = time.monotonic()
    old_handler = cast("signal.Handlers", signal.getsignal(signal.SIGALRM))
    old_timer = signal.getitimer(signal.ITIMER_REAL)
    path = None
    fd = None
    src = None
    dst = None

    check = _deadline_check(start, deadline_seconds)
    signal.signal(signal.SIGALRM, _alarm_expired)
    signal.setitimer(signal.ITIMER_REAL, deadline_seconds)
    try:
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})
        try:
            fd, path = tempfile.mkstemp(prefix=".spi-prechange-", suffix=".sqlite", dir=directory)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        os.close(fd)
        fd = None
        src, dst = _open_connections(source, path, deadline_seconds)
        page_row = src.execute("PRAGMA page_size").fetchone()
        page_size = int(page_row[0])
        src.backup(
            dst,
            pages=128,
            progress=_progress_guard(check, page_size, max_bytes),
            sleep=0.01,
        )
        dst.set_progress_handler(lambda: int(time.monotonic() - start >= deadline_seconds), 100)
        if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            msg = "backup integrity failure"
            raise RuntimeError(msg)
        check()
        dst.close()
        dst = None
        src.close()
        src = None
        _emit_backup(path, max_bytes, check)
    finally:
        context = _BackupContext(
            fd=fd,
            path=path,
            dst=dst,
            src=src,
            old_handler=old_handler,
            old_timer=old_timer,
            start=start,
        )
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})
        signal.setitimer(signal.ITIMER_REAL, 0)
        try:
            errors = _close_resources(context)
            errors.extend(_unlink_output(context.path))
        finally:
            _restore_alarm(mask, context)
        if errors:
            raise errors[0]


def main() -> None:
    """Run the backup from CLI arguments and report only an opaque failure flag.

    SQLite messages, paths, source data and credentials are never
    exposed, and interpreter shutdown is bypassed so a broken or
    blocked stdout pipe is not re-flushed.
    """
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", default="/data/spi.sqlite")
    p.add_argument("--private-pvc-directory", required=True)
    p.add_argument("--deadline-seconds", type=float, default=60)
    a = p.parse_args()
    try:
        backup(a.source, a.private_pvc_directory, deadline_seconds=a.deadline_seconds)
    except (ValueError, RuntimeError, TimeoutError, OSError, sqlite3.Error):
        print("BACKUP_FAILED: output invalid; delete private host file", file=sys.stderr)
        os._exit(1)


if __name__ == "__main__":
    main()
