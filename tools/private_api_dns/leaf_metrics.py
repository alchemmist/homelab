"""Publish expiry of the canonical regional PEM, never private material or wire identity."""

import argparse
from pathlib import Path
import ssl
import subprocess
import time

from .unit_metrics import REGIONS, write_metrics


def collect(directory, region, bundle):
    # Read subject and expiry together from the same openssl invocation/inode.
    fields = subprocess.check_output(
        [
            "openssl",
            "x509",
            "-in",
            bundle,
            "-noout",
            "-subject",
            "-nameopt",
            "RFC2253",
            "-enddate",
        ],
        text=True,
        stderr=subprocess.DEVNULL,
        timeout=4,
    ).splitlines()
    values = dict(line.split("=", 1) for line in fields)
    if (
        region not in REGIONS
        or values.get("subject") != f"CN=socrat-api-readyz-{region}"
    ):
        raise ValueError("UNEXPECTED_LEAF_SUBJECT")
    end = ssl.cert_time_to_seconds(values["notAfter"])
    expiry = (
        f'socrat_private_api_probe_file_not_after_seconds{{region="{region}"}} {end}'
    )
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
