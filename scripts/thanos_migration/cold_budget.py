"""Bound the offline window and meter each source frame without accumulating idle credit."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from .cold_tree import CHUNK, require

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import BinaryIO


MAX_MIB_PER_SECOND = 8


class Window:
    """Use a fixed UTC cutoff and a monotonic backstop, never a sliding timeout."""

    def __init__(self, guard: Callable[[], bool], cutoff: int) -> None:
        """Reject past cutoffs and leave at least twelve hours outside the worker budget."""
        start = time.monotonic()
        require(valid=type(cutoff) is int and cutoff > 0)
        remaining = cutoff - time.time()
        require(valid=0 < remaining <= 36 * 3600)
        self.end = start + remaining
        self.cutoff = cutoff
        self.guard = guard
        self.closed = False

    def __call__(self) -> bool:
        """Latch any denial, including expiry during an observer read."""
        if self.closed:
            return False
        self.closed = True
        if (
            time.monotonic() < self.end
            and time.time() < self.cutoff
            and self.guard() is True
            and time.monotonic() < self.end
            and time.time() < self.cutoff
        ):
            self.closed = False
        return not self.closed


class Meter:
    """Charge headers, data and trailer to the same byte budget before each write."""

    def __init__(self, writer: BinaryIO, window: Window, mib_per_second: int) -> None:
        """Bind one output stream to its reviewed ceiling and admission window."""
        require(valid=type(mib_per_second) is int and 1 <= mib_per_second <= MAX_MIB_PER_SECOND)
        self.writer = writer
        self.window = window
        self.rate = mib_per_second * CHUNK
        self.next_write = time.monotonic()

    def write(self, block: bytes) -> int:
        """Allow one chunk of burst; a blocked socket never banks future throughput."""
        require(valid=0 < len(block) <= CHUNK and self.window())
        delay = self.next_write - time.monotonic()
        if delay > 0:
            time.sleep(delay)
            require(valid=self.window())
        self.next_write = time.monotonic() + len(block) / self.rate
        return self.writer.write(block)

    def flush(self) -> None:
        """Recheck permission before flushing buffered data."""
        require(valid=self.window())
        self.writer.flush()
