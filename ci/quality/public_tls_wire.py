"""Credential-free TLS observations: a trusted leaf is not proof of local termination."""

import hashlib
import ipaddress
import json
import re
import socket
import ssl
from concurrent.futures import ThreadPoolExecutor

import yaml

from ci.quality.public_dns_snapshot import EXPECTED_SITES, questions
from ci.quality.public_web_catalog import CATALOG


def wire(host: str, ip: str) -> str:
    """One TLS handshake against the reviewed frontend; never trust it further."""
    try:
        with (
            socket.create_connection((ip, 443), timeout=4) as raw,
            ssl.create_default_context().wrap_socket(raw, server_hostname=host) as conn,
        ):
            presented = conn.getpeercert(binary_form=True)
            if presented is None:
                return "tls-failed"
            return hashlib.sha256(presented).hexdigest()
    except ssl.SSLCertVerificationError:
        return "untrusted"
    except ssl.SSLError:
        return "tls-failed"
    except OSError:
        return "not-connected"


def main() -> int:
    """Report each handshake independently. Never connect to a DNS-derived address."""
    catalog = yaml.safe_load(CATALOG.read_text())
    ips = {s: str(ipaddress.IPv4Address(v["publicIP"])) for s, v in catalog["replicas"].items()}
    if set(ips) != EXPECTED_SITES or len(set(ips.values())) != len(EXPECTED_SITES):
        raise ValueError("unexpected entrance inventory")
    rows = {}
    with ThreadPoolExecutor(3) as pool:
        for host in questions(catalog):
            rows[host] = dict(
                zip(ips, pool.map(lambda ip: wire(host, ip), ips.values()), strict=True)
            )
    ok = all(re.fullmatch(r"[0-9a-f]{64}", leaf) for row in rows.values() for leaf in row.values())
    print(json.dumps({"trusted": bool(ok), "leafByHost": rows}, sort_keys=True))
    return int(not ok)


if __name__ == "__main__":
    raise SystemExit(main())
