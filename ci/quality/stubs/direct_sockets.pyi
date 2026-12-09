"""Typed surface of the watchdog runtime direct socket helpers."""


def parent_owns_barrier(
    lines: object, pid: int, dev: object, ino: object
) -> bool:
    """Report whether the pid owns the barrier advisory lock."""
    ...


def verify_nl_writer_exit(receipt: dict[str, object]) -> None:
    """Verify the NL writer container actually exited, not a projection."""
    ...
