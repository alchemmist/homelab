"""Collect GPU metrics via nvidia-smi for Prometheus text exposition."""

import argparse
import csv
import io
import json
import math
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Never

FIELDS = (
    ("temperature.gpu", "temperature_celsius", 1),
    ("utilization.gpu", "utilization_ratio", 0.01),
    ("utilization.memory", "memory_utilization_ratio", 0.01),
    ("memory.used", "memory_used_bytes", 1048576),
    ("memory.total", "memory_total_bytes", 1048576),
    ("power.draw", "power_watts", 1),
    ("power.limit", "power_limit_watts", 1),
    ("fan.speed", "fan_speed_ratio", 0.01),
    ("clocks.current.graphics", "clock_graphics_hertz", 1000000),
    ("clocks.current.memory", "clock_memory_hertz", 1000000),
    ("pstate", "performance_state", 1),
)
REASONS = (
    "sw_thermal_slowdown",
    "hw_thermal_slowdown",
    "sw_power_cap",
    "hw_power_brake_slowdown",
)
QUERY = (
    ["uuid", "name", "index"]
    + [field[0] for field in FIELDS]
    + ["clocks_event_reasons." + reason for reason in REASONS]
)


def sample(name: str, labels: dict[str, str], value: float) -> str:
    """Render one Prometheus text exposition sample line."""
    suffix = (
        "{"
        + ",".join(key + "=" + json.dumps(label_value) for key, label_value in labels.items())
        + "}"
        if labels
        else ""
    )
    return name + suffix + " " + format(value, ".15g") + "\n"


def _metric_lines(labels: dict[str, str], row: list[str]) -> list[str]:
    """Convert one GPU query row into its numeric metric lines."""
    metrics: list[str] = []
    for (_, metric, factor), cell in zip(FIELDS, row[3:], strict=False):
        metric_cell = cell[1:] if metric == "performance_state" and cell.startswith("P") else cell
        try:
            value = float(metric_cell) * factor
        except ValueError:
            continue
        if math.isfinite(value):
            metrics.append(sample("socrat_gpu_" + metric, labels, value))
    for reason, active in zip(REASONS, row[3 + len(FIELDS) :], strict=False):
        if active in ("Active", "Not Active"):
            metrics.append(
                sample(
                    "socrat_gpu_throttle_active",
                    {**labels, "reason": reason},
                    float(active == "Active"),
                )
            )
    return metrics


def parse_metrics(output: str) -> str:
    """Parse one nvidia-smi CSV output into Prometheus text exposition."""
    metrics: list[str] = []
    count = 0
    for cells in csv.reader(io.StringIO(output), skipinitialspace=True):
        if not cells:
            continue
        if len(cells) != len(QUERY):
            msg = "Unexpected NVIDIA query column count"
            raise ValueError(msg)
        row = [value.strip() for value in cells]
        if not row[0].startswith("GPU-"):
            msg = "Invalid NVIDIA GPU identity"
            raise ValueError(msg)
        labels = dict(zip(("uuid", "name", "index"), row[:3], strict=False))
        count += 1
        metrics.extend(_metric_lines(labels, row))
    if not count:
        msg = "No NVIDIA GPU returned"
        raise ValueError(msg)
    return "".join(metrics)


def atomic_write(destination: Path, content: str) -> None:
    """Publish one file atomically through a sibling temporary file."""
    descriptor, temporary = tempfile.mkstemp(prefix=".nvidia-", dir=destination.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "w") as stream:
            stream.write(content)
            stream.flush()
            os.fchmod(stream.fileno(), 0o644)
            os.fsync(stream.fileno())
        temporary_path.replace(destination)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def collect(binary: str, destination: str) -> int:
    """Collect one GPU metrics sample and publish the reviewed exposition."""
    success = 0
    metrics = ""
    try:
        result = subprocess.run(
            [binary, "--query-gpu=" + ",".join(QUERY), "--format=csv,noheader,nounits"],
            check=True,
            capture_output=True,
            text=True,
            timeout=20,
            env={**os.environ, "LC_ALL": "C"},
        )
        metrics = parse_metrics(result.stdout)
        success = 1
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    metrics += sample("socrat_gpu_collection_success", {}, success)
    metrics += sample("socrat_gpu_collection_timestamp_seconds", {}, time.time())
    atomic_write(Path(destination), metrics)
    return success


def main() -> Never:
    """Execute the main operation."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", default="/usr/bin/nvidia-smi")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    raise SystemExit(0 if collect(args.binary, args.output) else 1)


if __name__ == "__main__":
    main()
