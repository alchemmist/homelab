"""Require recursive answers and real HTTPS after runner-local entrance isolation."""

import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor

import yaml

from ci.quality.common import command
from ci.quality.public_advertised_routes import check
from ci.quality.public_dns_snapshot import questions
from ci.quality.public_web_catalog import CATALOG

DIG = [
    "dig",
    "@127.0.0.1",
    "-p",
    "15353",
    "+tries=1",
    "+time=8",
    "+noall",
    "+comments",
    "+answer",
]


def answer(host: str, kind: str) -> list[str]:
    """Return the recursive answer lines for one DNS question through the dispatcher."""
    out = command([*DIG, host, kind], timeout=10).stdout
    if "status: NOERROR," not in out:
        failure = "unsuccessful recursive answer"
        raise ValueError(failure)
    return [line.split()[-1] for line in out.splitlines() if line and not line.startswith(";")]


def main() -> int:
    """Classify every advertised route after the runner-local isolation change."""
    catalog = yaml.safe_load(CATALOG.read_text())
    ip = catalog["replicas"][os.environ["SITE"]]["publicIP"]

    def probe(host: str) -> tuple[str, str]:
        try:
            addresses = answer(host, "A")
            v6 = answer(host, "AAAA")
            if addresses != [ip] or v6:
                return host, "unexpected-dns"
            verdict = check(host, addresses[0])
            return host, verdict if answer(host, "A") == addresses else "changed-dns"
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
            return host, "resolution-failed"

    with ThreadPoolExecutor(4) as pool:
        results = dict(pool.map(probe, questions(catalog)))
    print(json.dumps(results, sort_keys=True))
    return int(any(v != "matched" for v in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
