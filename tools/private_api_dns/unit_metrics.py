"""One-shot local system-unit observation for node exporter's textfile collector."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile
import time

REGIONS = ("home", "moscow", "nl")
UNIT = "private-kubernetes-api.service"


def render(region, props, observed):
    if region not in REGIONS or props.get("LoadState") != "loaded":
        raise ValueError("UNIT_NOT_OBSERVED")
    state = props.get("ActiveState")
    if state not in (
        "active",
        "inactive",
        "failed",
        "activating",
        "deactivating",
        "reloading",
        "maintenance",
        "refreshing",
    ):
        raise ValueError("UNKNOWN_UNIT_STATE")
    return (
        f'socrat_private_api_unit_active{{region="{region}"}} {int(state == "active")}\n'
        f'socrat_private_api_unit_observed_seconds{{region="{region}"}} {observed}\n'
    )


def collect(directory, region, *, systemctl=("systemctl",), unit=UNIT):
    raw = subprocess.check_output(
        [*systemctl, "show", "--property=LoadState,ActiveState", unit],
        text=True,
        timeout=4,
    )
    content = render(
        region, dict(line.split("=", 1) for line in raw.splitlines()), int(time.time())
    )
    write_metrics(directory, "private-api-unit.prom", content)


def write_metrics(directory, name, content):
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(content.encode())
            f.flush()
            os.fchmod(f.fileno(), 0o644)
            os.fsync(f.fileno())
            os.replace(tmp, directory / name)
        finally:
            tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("region", choices=REGIONS)
    p.add_argument("directory", type=Path)
    a = p.parse_args()
    collect(a.directory, a.region)
