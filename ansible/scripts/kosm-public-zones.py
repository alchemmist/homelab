"""Render confirmed Kosm domains for the host CoreDNS auto plugin."""

import argparse
import ipaddress
import json
import os
import re
import tempfile
import time
import urllib.request
from pathlib import Path

FEED = "https://kosm.apps.socrat.alchemmist.xyz/v1/public-domains"
NAMESERVERS = tuple(f"ns{number}.alchemmist.xyz." for number in (1, 2, 3))
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
DOMAIN = re.compile(rf"{LABEL}(?:\.{LABEL})+")
FEED_LIMIT = 1024 * 1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keep the request on the configured HTTPS feed."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """Refuse redirects."""
        return None


def confirmed_domains() -> list[str]:
    opener = urllib.request.build_opener(NoRedirect())
    with opener.open(FEED, timeout=8) as response:
        raw = response.read(FEED_LIMIT + 1)
    if len(raw) > FEED_LIMIT:
        raise ValueError("the Kosm domain feed exceeded its size limit")
    domains = json.loads(raw)
    if not isinstance(domains, list) or not all(valid_domain(item) for item in domains):
        raise ValueError("the Kosm domain feed contains an invalid domain")
    return sorted(set(domains))


def valid_domain(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= 248
        and DOMAIN.fullmatch(value) is not None
        and value != "alchemmist.xyz"
        and not value.endswith(".alchemmist.xyz")
    )


def render_zone(domain: str, address: ipaddress.IPv4Address, serial: int) -> str:
    soa = (
        f"@ IN SOA {NAMESERVERS[0]} hostmaster.alchemmist.xyz. {serial} 60 60 86400 60"
    )
    records = "\n".join(f"@ IN NS {server}" for server in NAMESERVERS)
    return f"$ORIGIN {domain}.\n$TTL 60\n{soa}\n{records}\n@ IN A {address}\n"


def publish_zones(
    directory: Path, domains: list[str], address: ipaddress.IPv4Address
) -> None:
    for domain in domains:
        path = directory / f"db.{domain}"
        serial = int(time.time())
        if path.exists():
            previous = path.read_text()
            previous_serial = int(previous.splitlines()[2].split()[5])
            if previous == render_zone(domain, address, previous_serial):
                continue
            serial = max(serial, previous_serial + 1)
        content = render_zone(domain, address, serial)
        with tempfile.NamedTemporaryFile(
            mode="w", dir=directory, delete=False
        ) as handle:
            temporary = Path(handle.name)
            try:
                handle.write(content)
                handle.flush()
                os.fchmod(handle.fileno(), 0o644)
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
    desired = {f"db.{domain}" for domain in domains}
    for path in directory.glob("db.*"):
        if path.name not in desired:
            path.unlink()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--address", type=ipaddress.IPv4Address, required=True)
    args = parser.parse_args()
    publish_zones(args.directory, confirmed_domains(), args.address)


if __name__ == "__main__":
    main()
