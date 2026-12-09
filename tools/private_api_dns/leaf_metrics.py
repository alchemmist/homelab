"""Publish expiry of the canonical regional PEM, never private material or wire identity."""

import argparse
from pathlib import Path
import subprocess
import time

from .probe_slot import expiry_metric
from .unit_metrics import REGIONS, write_metrics


def collect(directory, region, bundle):
    # x509 emits only the public leaf; never hand the combined PEM to a metrics writer.
    leaf = subprocess.check_output(
        ["openssl", "x509", "-in", bundle, "-outform", "PEM"],
        stderr=subprocess.DEVNULL,
        timeout=4,
    )
    expiry = expiry_metric(region, leaf)
    write_metrics(
        directory,
        "private-api-probe-expiry.prom",
        f'{expiry}\nsocrat_private_api_probe_file_observed_seconds{{region="{region}"}} {int(time.time())}\n',
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("region", choices=REGIONS)
    p.add_argument("directory", type=Path)
    a = p.parse_args()
    collect(a.directory, a.region, Path("/etc/private-api/readyz-client.pem"))
