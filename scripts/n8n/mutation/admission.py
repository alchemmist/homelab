"""Limit mutmut submissions inside the disposable sandbox, never interrupt running tests."""

import sys
import time
from importlib import import_module
from pathlib import Path
from typing import Protocol, cast

MIB = 1024**2
RECOVERY_SECONDS = 30


class Runner(Protocol):
    """The two mutmut queue methods used for admission."""

    def pending_count(self) -> int:
        """Return outstanding test jobs."""
        ...

    def has_capacity(self) -> bool:
        """Check the native queue limit."""
        ...


def budget(available: int, working: int) -> int:
    """Reserve host memory and leave space below MemoryHigh, in MiB."""
    for slots, reserve, ceiling in (
        (8, 4096, 1450),
        (6, 3584, 1575),
        (4, 3072, 1700),
        (2, 2304, 2000),
        (1, 1536, 2300),
    ):
        if available >= reserve and working < ceiling:
            return slots
    return 0


def sample() -> int:
    """Count anonymous, kernel and shared memory but not reclaimable filesystem cache."""
    try:
        host = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
        stats = dict(line.split() for line in Path("/memory.stat").read_text().splitlines())
        working = sum(int(stats[k]) for k in ("anon", "kernel", "shmem"))
        return budget(int(host["MemAvailable"].split()[0]) // 1024, working // MIB)
    except (OSError, KeyError, ValueError, IndexError):
        return 1


class Gate:
    """Drain pending work under pressure; wait only with an empty result queue."""

    def __init__(self, runner: Runner) -> None:
        """Retain the original capacity check before wrapping it."""
        self.pending = runner.pending_count
        self.capacity = runner.has_capacity
        self.limit = 1
        self.changed = time.monotonic()

    def __call__(self) -> bool:
        """Permit one submission only if both limits allow it."""
        while self.capacity():
            target = sample()
            now = time.monotonic()
            if target < self.limit or (
                target > self.limit and now - self.changed >= RECOVERY_SECONDS
            ):
                self.limit = min(target, self.limit + 1)
                self.changed = now
                print(f"Mutation admission: {self.limit} slots", flush=True)
            if self.limit or self.pending():
                return self.pending() < self.limit
            time.sleep(5)
        return False


def main() -> None:
    """Keep the repository launcher and mutmut CLI; narrow only queue capacity."""
    cli = import_module("mutmut.__main__")
    factory = cli.get_mutant_runner

    def bounded(max_workers: int = 1) -> Runner:
        runner = factory(max_workers)
        runner.has_capacity = Gate(runner)
        return cast("Runner", runner)

    vars(cli)["get_mutant_runner"] = bounded
    sys.exit(cli.cli())


if __name__ == "__main__":
    main()
