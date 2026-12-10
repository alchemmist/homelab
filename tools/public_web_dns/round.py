"""Collect one selected entrance per managed owner with the reviewed HTTPS checks."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from ci.quality.public_advertised_routes import check

ROOT = Path(__file__).resolve().parents[2]
SITES = {"home": "109.173.40.247", "moscow": "91.189.82.238", "nl": "109.120.141.60"}


def choose(owner: str) -> tuple[str, str | None]:
    """Choose the first entrance that currently admits this zone writer."""
    host = "alchemmist.xyz" if owner == "@" else owner + ".alchemmist.xyz"
    for site, ip in SITES.items():
        if check(host, ip) == "matched":
            return owner, site
    return owner, None


if __name__ == "__main__":
    owners = yaml.safe_load(
        (ROOT / "ansible/inventory/group_vars/public_zone_writers.yml").read_text()
    )["public_dns_self_ip_owners"]
    with ThreadPoolExecutor(5) as pool:
        print(json.dumps(dict(pool.map(choose, owners)), sort_keys=True))
