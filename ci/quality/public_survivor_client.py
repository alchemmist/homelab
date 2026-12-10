"""Read-only client gate for one proposed survivor. Never creates or certifies an outage."""

import argparse
import ipaddress
import json
import socket
from concurrent.futures import ThreadPoolExecutor

import yaml

from ci.quality.public_advertised_routes import PATHS, check
from ci.quality.public_dns_snapshot import EXPECTED_SITES, questions
from ci.quality.public_web_catalog import CATALOG

DISTINCT_SITES = 3

__all__ = ["check", "sample", "socket"]


def exclusive(host: str, expected: str) -> str:
    """Reject mixed, missing and IPv6 answers before opening any HTTPS connection."""
    try:
        answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        return "resolution-failed"
    observed = {str(item[4][0]) for item in answers}
    return "exclusive" if observed == {expected} else "not-exclusive"


def sample(host: str, expected: str) -> str:
    """Probe a survivor's HTTPS contract before and after DNS re-resolution."""
    before = exclusive(host, expected)
    if before != "exclusive":
        return before
    result = check(host, expected)
    if exclusive(host, expected) != "exclusive":
        return "dns-not-confirmed-after-https"
    return "client-contract-matched" if result == "matched" else result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", choices=sorted(EXPECTED_SITES))
    site = parser.parse_args().site
    catalog = yaml.safe_load(CATALOG.read_text())
    ips = {k: str(ipaddress.IPv4Address(v["publicIP"])) for k, v in catalog["replicas"].items()}
    names = questions(catalog)
    if (
        set(ips) != EXPECTED_SITES
        or len(set(ips.values())) != DISTINCT_SITES
        or set(names) != set(PATHS)
    ):
        msg = "unreviewed or incomplete client inventory"
        raise ValueError(msg)
    with ThreadPoolExecutor(3) as pool:
        rows = dict(zip(names, pool.map(lambda host: sample(host, ips[site]), names), strict=True))
    print(json.dumps({"site": site, "clientOnly": rows, "outageVerified": False}, sort_keys=True))
    return int(any(v != "client-contract-matched" for v in rows.values()))


if __name__ == "__main__":
    raise SystemExit(main())
