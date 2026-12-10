"""Observe two natural Home textfile updates; never open files for write or request sudo."""

import subprocess
import time

from .textfile_canary import query

HOST_FILE = "/var/lib/node_exporter/textfile_collector/wg-socrat-mesh.prom"
EXPR = (
    'node_textfile_mtime_seconds{job="node-exporter",file="/host/root'
    + HOST_FILE
    + '"}'
    ' and on(instance,job) node_uname_info{nodename="socrat-0",job="node-exporter"}'
)


def observe(sample, read, clock=time.monotonic, pause=time.sleep):
    seen = set()
    matched = []
    source = None
    end = clock() + 120
    while clock() < end:
        seen.add(sample())
        rows = read(EXPR)
        if len(rows) != 1:
            raise ValueError("EXPECTED_UNIQUE_HOME_MTIME")
        value = float(rows[0]["value"][1])
        labels = rows[0]["metric"]
        if source is not None and labels != source:
            raise ValueError("SOURCE_LABEL_DRIFT")
        source = labels
        if value in seen and (not matched or value > matched[-1]):
            matched.append(int(value))
            if len(matched) == 2:
                return matched
        pause(2)
    raise TimeoutError("TWO_NATURAL_GENERATIONS_NOT_CONFIRMED")


def stat_home():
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
