"""Credential-free TLS observations: a trusted leaf is not proof of local termination."""

import hashlib
import ipaddress
import json
import re
import socket
import ssl
import sys
from concurrent.futures import ThreadPoolExecutor

import yaml

from ci.quality.public_dns_snapshot import EXPECTED_SITES, questions
from ci.quality.public_web_catalog import CATALOG


def wire(host: str, ip: str, *, timeout: float = 4, context: ssl.SSLContext | None = None) -> str:
    """One TLS handshake against the reviewed frontend; never trust it further."""
    try:
        raw = socket.create_connection((ip, 443), timeout=timeout)
    except TimeoutError:
        return "tcp-timeout"
    except OSError:
        return "tcp-failed"
    return _trusted_leaf(raw, host, context)


def _trusted_leaf(raw: socket.socket, host: str, context: ssl.SSLContext | None) -> str:
    try:
        with (
            raw,
            (context or ssl.create_default_context()).wrap_socket(
                raw, server_hostname=host
            ) as conn,
        ):
            presented = conn.getpeercert(binary_form=True)
            if presented is None:
                return "tls-failed"
            return hashlib.sha256(presented).hexdigest()
    except ssl.SSLCertVerificationError:
        return "untrusted"
    except ssl.SSLError:
        return "tls-failed"
    except TimeoutError:
        return "tls-timeout"
    except OSError:
        return "tls-io-failed"


def main() -> int:
    """Report each handshake independently. Never connect to a DNS-derived address."""
    catalog = yaml.safe_load(CATALOG.read_text())
    ips = {s: str(ipaddress.IPv4Address(v["publicIP"])) for s, v in catalog["replicas"].items()}
    if set(ips) != EXPECTED_SITES or len(set(ips.values())) != len(EXPECTED_SITES):
        reason = "unexpected entrance inventory"
        raise ValueError(reason)
    rows = {}
    with ThreadPoolExecutor(3) as pool:
        for host in questions(catalog):
            rows[host] = dict(
                zip(ips, pool.map(lambda ip, host=host: wire(host, ip), ips.values()), strict=True)
            )
    ok = all(re.fullmatch(r"[0-9a-f]{64}", leaf) for row in rows.values() for leaf in row.values())
    sys.stdout.write(json.dumps({"trusted": bool(ok), "leafByHost": rows}, sort_keys=True) + "\n")
    return int(not ok)


if __name__ == "__main__":
    raise SystemExit(main())
