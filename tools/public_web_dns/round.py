"""Collect one selected entrance per managed owner with the reviewed HTTPS checks."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from ci.quality.public_advertised_routes import check

ROOT = Path(__file__).resolve().parents[2]
KOSM_WILDCARD = "*.apps.socrat"
KOSM_CANARY = "kosm.apps.socrat.alchemmist.xyz"
KOSM_SUFFIX_CANARY = "canary.apps.socrat.alchemmist.xyz"
SITES = {"home": "109.173.40.247", "moscow": "91.189.82.238", "nl": "109.120.141.60"}


def probe_host(owner: str) -> str:
    """Map the managed wildcard to the stable API canary."""
    if owner == KOSM_WILDCARD:
        return KOSM_CANARY
    if owner == "@":
        return "alchemmist.xyz"
    return owner + ".alchemmist.xyz"


def choose(owner: str) -> tuple[str, str | None]:
    """Choose the first entrance that admits this zone writer.

    The managed Kosm wildcard is exercised through the reviewed API and
    suffix canaries, matching only when both canaries are admitted.
    """
    host = probe_host(owner)
    hosts = (host, KOSM_SUFFIX_CANARY) if owner == KOSM_WILDCARD else (host,)
    for site, ip in SITES.items():
        if all(check(candidate, ip) == "matched" for candidate in hosts):
            return owner, site
    return owner, None


if __name__ == "__main__":
    owners = yaml.safe_load(
        (ROOT / "ansible/inventory/group_vars/public_zone_writers.yml").read_text()
    )["public_dns_self_ip_owners"]
    with ThreadPoolExecutor(5) as pool:
        print(json.dumps(dict(pool.map(choose, owners)), sort_keys=True))
