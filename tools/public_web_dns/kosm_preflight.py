"""Check the exact Kosm pilot names against the reviewed public entrances."""

import json

from ci.quality.public_advertised_routes import KOSM_PILOT, check
from tools.public_web_dns.round import SITES


def main() -> int:
    """Report TLS and application verdicts without publishing DNS."""
    results = {
        host: {site: check(host, address) for site, address in SITES.items()} for host in KOSM_PILOT
    }
    print(json.dumps(results, indent=2))
    return int(
        any(verdict != "matched" for sites in results.values() for verdict in sites.values())
    )


if __name__ == "__main__":
    raise SystemExit(main())
