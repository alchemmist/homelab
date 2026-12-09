"""Minimum NL memory and disk reserve before withdrawing a serving writer."""

import os
from pathlib import Path


def require_capacity():
    fields = Path("/proc/meminfo").read_text().splitlines()
    [available] = [row.split() for row in fields if row.startswith("MemAvailable:")]
    if available[2:] != ["kB"] or int(available[1]) < 512 * 1024:
        raise RuntimeError("Insufficient memory reserve to withdraw serving NL writer")
    for path in ("/var/lib/rancher/k3s", "/srv/x-ui-lab/db"):
        fs = os.statvfs(path)
        if fs.f_bavail * fs.f_frsize < 2 * 1024**3:
            raise RuntimeError(
                "Insufficient disk reserve to withdraw serving NL writer"
            )
