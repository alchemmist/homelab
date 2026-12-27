"""Observe two natural Home textfile updates; never open files for write or request sudo."""

import subprocess
import time
from typing import TYPE_CHECKING, cast

from .textfile_canary import query

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

OBSERVE_BUDGET_SECONDS = 120
PAUSE_SECONDS = 2
NATURAL_GENERATIONS_REQUIRED = 2

HOST_FILE = "/var/lib/node_exporter/textfile_collector/wg-socrat-mesh.prom"
EXPR = (
    'node_textfile_mtime_seconds{job="node-exporter",file="/host/root' + HOST_FILE + '"}'
    ' and on(instance,job) node_uname_info{nodename="socrat-0",job="node-exporter"}'
)


def observe(
    sample: "Callable[[], int]",
    read: "Callable[[str], list[Mapping[str, object]]]",
    clock: "Callable[[], float]" = time.monotonic,
    pause: "Callable[[float], None]" = time.sleep,
) -> "list[int]":
    """Observe two strictly increasing natural generations of the Home series."""
    seen: set[float] = set()
    matched: list[int] = []
    source: Mapping[str, object] | None = None
    end = clock() + OBSERVE_BUDGET_SECONDS
    while clock() < end:
        seen.add(sample())
        rows = read(EXPR)
        if len(rows) != 1:
            msg = "EXPECTED_UNIQUE_HOME_MTIME"
            raise ValueError(msg)
        value = float(cast("str", cast("list[object]", rows[0]["value"])[1]))
        labels = cast("Mapping[str, object]", rows[0]["metric"])
        if source is not None and labels != source:
            msg = "SOURCE_LABEL_DRIFT"
            raise ValueError(msg)
        source = labels
        if value in seen and (not matched or value > matched[-1]):
            matched.append(int(value))
            if len(matched) == NATURAL_GENERATIONS_REQUIRED:
                return matched
        pause(PAUSE_SECONDS)
    msg = "TWO_NATURAL_GENERATIONS_NOT_CONFIRMED"
    raise TimeoutError(msg)


def stat_home() -> int:
    """Read the Home file mtime over the reviewed ssh batch probe."""
    return int(
        subprocess.check_output(
            [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "StrictHostKeyChecking=yes",
                "socrat-0",
                "stat -c %Y -- " + HOST_FILE,
            ],
            timeout=6,
        )
    )


if __name__ == "__main__":
    print(
        "Matched increasing Home file mtimes in one stable Prometheus series:",
        *observe(stat_home, query),
    )
