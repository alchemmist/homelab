"""Measure the system resolver's first-choice public TLS path without forced DNS or fallback."""

import ipaddress
import json
import re
import socket
from concurrent.futures import ThreadPoolExecutor

import yaml

from ci.quality.public_dns_snapshot import EXPECTED_SITES, questions
from ci.quality.public_tls_wire import wire
from ci.quality.public_web_catalog import CATALOG


def first_choice(host: str, sites: dict[str, str]) -> dict[str, object]:
    """Use a single ordinary lookup. Never dial an address outside the reviewed inventory."""
    try:
        answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    except OSError:
        return {"result": "resolution-failed"}
    addresses = list(dict.fromkeys(str(row[4][0]) for row in answers))
    if not addresses or any(ip not in sites for ip in addresses):
        return {"result": "empty-or-unreviewed-answer"}
    chosen = addresses[0]
    leaf = wire(host, chosen)
    return {
        "orderedSites": [sites[ip] for ip in addresses],
        "result": "trusted" if re.fullmatch(r"[0-9a-f]{64}", leaf) else leaf,
    }


def main() -> int:
    """Fail the sample when the first address fails even if another works."""
    catalog = yaml.safe_load(CATALOG.read_text())
    replicas = catalog["replicas"]
    sites = {str(ipaddress.IPv4Address(v["publicIP"])): s for s, v in replicas.items()}
    if set(sites.values()) != EXPECTED_SITES or set(replicas) != EXPECTED_SITES:
        msg = "unexpected entrance inventory"
        raise ValueError(msg)
    names = questions(catalog)
    with ThreadPoolExecutor(3) as pool:
        rows = dict(
            zip(names, pool.map(lambda host: first_choice(host, sites), names), strict=True)
        )
    print(json.dumps({"systemFirstChoice": rows}, sort_keys=True))
    return int(any(row["result"] != "trusted" for row in rows.values()))


if __name__ == "__main__":
    raise SystemExit(main())
