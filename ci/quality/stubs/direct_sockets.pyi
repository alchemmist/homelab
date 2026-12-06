"""Typed surface of the watchdog runtime direct socket helpers."""


def parent_owns_barrier(
    lines: object, pid: int, dev: object, ino: object
) -> bool:
    """Report whether the pid owns the barrier advisory lock."""
    ...
