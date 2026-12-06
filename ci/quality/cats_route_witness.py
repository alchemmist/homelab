"""Read fixed Cats build assets without executing them or following HTML links."""

import hashlib
import ipaddress
import json
import subprocess

import yaml

from ci.quality.common import raw_command
from ci.quality.public_web import CATALOG

HOST = "cats.alchemmist.xyz"
CURL = "/usr/bin/curl"
MIN_LOOPBACK_PORT = 1024
MAX_LOOPBACK_PORT = 65535
REQUIRED_SITES = {"home", "nl", "moscow"}
REQUIRED_ENTRANCE_COUNT = 3
BUILD = {
    "/": ("text/html", 567, "f59b6c414b83add8828db1689f29231a6bc4a6978dbac0705890b4e40545207f"),
    "/assets/index-BPBWC2yJ.css": (
        "text/css",
        4447,
        "f6462c2fb2607579c706eab17f87de48a8959b30cb9001588442ee48ac8a1c98",
    ),
    "/assets/index-BubsrN33.js": (
        "application/javascript",
        228781,
        "d6fb19d532a66f53ce2815aff98c85c68d4cd232a1776f7c236081cdae17c077",
    ),
}


def matches(path: str, output: bytes) -> bool:
    """Check one fetched asset against the reviewed build pin."""
    body, sep, meta = output.rpartition(b"\n")
    mime, size, digest = BUILD[path]
    return bool(
        sep
        and meta.partition(b";")[0] == ("200 " + mime).encode()
        and len(body) == size
        and hashlib.sha256(body).hexdigest() == digest
    )


def sample(*, ip: str | None = None, port: int | None = None) -> "dict[str, bool]":
    """Probe every fixed build asset over one reviewed transport."""
    if (ip is None) == (port is None):
        msg = "choose one reviewed transport"
        raise ValueError(msg)
    if ip is not None:
        args = ["--proto", "=https", "--resolve", f"{HOST}:443:{ipaddress.IPv4Address(ip)}"]
        base = "https://" + HOST
    else:
        if type(port) is not int or not MIN_LOOPBACK_PORT <= port <= MAX_LOOPBACK_PORT:
            msg = "invalid loopback port"
            raise ValueError(msg)
        args = ["--proto", "=http", "--header", "Host: " + HOST]
        base = f"http://127.0.0.1:{port}"
    rows: dict[str, bool] = {}
    for path, (_, size, _) in BUILD.items():
        try:
            r = raw_command(
                [
                    CURL,
                    "--disable",
                    "--noproxy",
                    "*",
                    "--silent",
                    "--max-time",
                    "8",
                    "--max-filesize",
                    str(size),
                    "--header",
                    "Accept-Encoding: identity",
                    "--write-out",
                    "\\n%{response_code} %{content_type}",
                    *args,
                    base + path,
                ],
                timeout=10,
            )
            rows[path] = r.returncode == 0 and matches(path, r.stdout)
        except (OSError, subprocess.TimeoutExpired):
            rows[path] = False
    return rows


def main() -> int:
    """Sample every reviewed entrance replica and report pass or fail."""
    sites = yaml.safe_load(CATALOG.read_text())["replicas"]
    ips = {s: str(ipaddress.IPv4Address(d["publicIP"])) for s, d in sites.items()}
    if set(ips) != REQUIRED_SITES or len(set(ips.values())) != REQUIRED_ENTRANCE_COUNT:
        msg = "unexpected entrance inventory"
        raise ValueError(msg)
    rows = {s: sample(ip=ip) for s, ip in ips.items()}
    print(json.dumps(rows, sort_keys=True))
    return int(not all(all(d.values()) for d in rows.values()))


if __name__ == "__main__":
    raise SystemExit(main())
