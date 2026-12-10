"""Elapsed-time clock for Linux owners that must age leases over host suspend."""

import time


def boot_elapsed():
    clock = getattr(time, "CLOCK_BOOTTIME", None)
    if clock is None:
        raise RuntimeError("SUSPEND_AWARE_CLOCK_REQUIRED")
    return time.clock_gettime(clock)
