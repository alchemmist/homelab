"""One-shot local system-unit observation for node exporter's textfile collector."""

import argparse
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

REGIONS = ("home", "moscow", "nl")
UNIT = "private-kubernetes-api.service"


def render(region: str, props: "dict[str, str]", observed: int) -> str:
    """Refuse unobserved or unknown unit states; render the two metrics."""
    if region not in REGIONS or props.get("LoadState") != "loaded":
        msg = "UNIT_NOT_OBSERVED"
        raise ValueError(msg)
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
        msg = "UNKNOWN_UNIT_STATE"
        raise ValueError(msg)
    return (
        f'socrat_private_api_unit_active{{region="{region}"}} {int(state == "active")}\n'
        f'socrat_private_api_unit_observed_seconds{{region="{region}"}} {observed}\n'
    )


def collect(
    directory: Path,
    region: str,
    *,
    systemctl: "Sequence[str]" = ("systemctl",),
    unit: str = UNIT,
) -> None:
    """Collect the LoadState/ActiveState pair into the textfile collector."""
    raw = subprocess.check_output(
        [*systemctl, "show", "--property=LoadState,ActiveState", unit],
        text=True,
        timeout=4,
    )
    content = render(
        region, dict(line.split("=", 1) for line in raw.splitlines()), int(time.time())
    )
    write_metrics(directory, "private-api-unit.prom", content)


def write_metrics(directory: Path, name: str, content: str) -> None:
    """Publish one atomically replaced textfile-collector metric file."""
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(content.encode())
            f.flush()
            os.fchmod(f.fileno(), 0o644)
            os.fsync(f.fileno())
            tmp.replace(directory / name)
        finally:
            tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("region", choices=REGIONS)
    p.add_argument("directory", type=Path)
    a = p.parse_args()
    collect(a.directory, a.region)
