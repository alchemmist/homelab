"""Elapsed-time clock for Linux owners that must age leases over host suspend."""

import time
from typing import cast


def boot_elapsed() -> float:
    """Elapsed-time clock for Linux owners that must age leases over host suspend."""
    clock = getattr(time, "CLOCK_BOOTTIME", None)
    if clock is None:
        msg = "SUSPEND_AWARE_CLOCK_REQUIRED"
        raise RuntimeError(msg)
    return time.clock_gettime(cast("int", clock))
