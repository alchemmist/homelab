"""Hosted observer: compare public certificate digests and anonymous native routes."""

import hashlib
import json
import os
import re
import socket
import ssl
from concurrent.futures import ThreadPoolExecutor

import yaml

from ci.quality.public_advertised_routes import check
from ci.quality.public_web_catalog import CATALOG


def main() -> int:
    """Compare live digests and anonymous routes against the issued inventory."""
    catalog = yaml.safe_load(CATALOG.read_text())
    ip = catalog["replicas"][os.environ["SITE"]]["publicIP"]
    names = {
        h
        for rows in catalog["hosts"].values()
        for h, row in rows.items()
        if row["dns"] == "managed"
    }
    expected = json.loads(os.environ["LEAVES"])
    if set(expected) != names or not all(
        re.fullmatch("[a-f0-9]{64}", value) for value in expected.values()
    ):
        failure = "Expected exactly the managed certificate fingerprint inventory"
        raise ValueError(failure)
    ctx = ssl.create_default_context()

    def observe(host: str) -> tuple[str, bool, str]:
        """Observe one host's certificate digest match and anonymous routes."""
        try:
            with (
                socket.create_connection((ip, 443), 5) as raw,
                ctx.wrap_socket(raw, server_hostname=host) as conn,
            ):
                cert = conn.getpeercert(binary_form=True)
                match = cert is not None and hashlib.sha256(cert).hexdigest() == expected[host]
            return host, match, check(host, ip)
        except OSError as err:
            return host, False, type(err).__name__

    with ThreadPoolExecutor(5) as pool:
        rows = list(pool.map(observe, sorted(names)))
    print(json.dumps(rows))
    return int(any(not ok or native != "matched" for _, ok, native in rows))


if __name__ == "__main__":
    raise SystemExit(main())
