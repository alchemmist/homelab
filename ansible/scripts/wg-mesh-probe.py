#!/usr/bin/env python3
"""Measure directed reachability on wg-socrat; atomically publish textfile metrics."""

import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

OUT = Path("/var/lib/node_exporter/textfile_collector")

PACKETS = re.compile(r"^3 packets transmitted, ([0-3]) received,.*$", re.MULTILINE)
NUMBER = r"([0-9]+(?:\.[0-9]+)?)"
RTT = re.compile(
    r"^rtt min/avg/max/mdev = " + "/".join([NUMBER] * 4) + r" ms(?:, pipe [0-9]+)?$", re.MULTILINE
)


def observations(labels: str, code: int, output: str) -> str:
    """Keep the exit-code signal independent of optional Linux iputils details."""
    lines = [f"socrat_wg_mesh_reachable{labels} {int(code == 0)}"]
    packets = PACKETS.findall(output)
    if len(packets) == 1 and code in (0, 1) and (code == 0) == (packets[0] != "0"):
        lines.append(f"socrat_wg_mesh_replies{labels} {packets[0]}")
        timings = RTT.findall(output)
        if code == 0 and len(timings) == 1:
            low, mean, high, _ = map(float, timings[0])
            if low <= mean <= high < float("inf"):
                lines.append(f"socrat_wg_mesh_rtt_mean_seconds{labels} {mean / 1000}")
                lines.append(f"socrat_wg_mesh_rtt_max_seconds{labels} {high / 1000}")
    return "\n".join(lines) + "\n"


def probe(peer: str) -> str:
    """Ping one peer over wg-socrat through `label=ip` and emit its metric line."""
    label, ip = peer.split("=", 1)
    result = subprocess.run(
        ["ping", "-n", "-I", "wg-socrat", "-q", "-c", "3", "-W", "2", ip],
        stdout=subprocess.PIPE,
        env={**os.environ, "LC_ALL": "C"},
        stderr=subprocess.DEVNULL,
        timeout=12,
        check=False,
    )
    labels = f'{{source="{sys.argv[1]}",target="{label}"}}'
    return observations(labels, result.returncode, result.stdout.decode("ascii", errors="replace"))


def main() -> None:
    """Probe all peers in parallel and atomically publish the metric file."""
    with ThreadPoolExecutor(max_workers=12) as pool:
        metrics = "".join(pool.map(probe, sys.argv[2:]))
    metrics += f'socrat_wg_mesh_checked_seconds{{source="{sys.argv[1]}"}} {int(time.time())}\n'
    with tempfile.NamedTemporaryFile(mode="w", dir=OUT, delete=False) as tmp:
        tmp.write(metrics)
    Path(tmp.name).chmod(0o644)
    Path(tmp.name).replace(OUT / "wg-socrat-mesh.prom")


if __name__ == "__main__":
    main()
