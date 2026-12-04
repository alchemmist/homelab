"""Require recursive answers and real HTTPS after runner-local entrance isolation."""

import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor

import yaml

from ci.quality.public_advertised_routes import check
from ci.quality.public_dns_snapshot import questions
from ci.quality.public_web_catalog import CATALOG


def answer(host, kind):
    out = subprocess.check_output(
        [
            "dig",
            "@127.0.0.1",
            "-p",
            "15353",
            "+tries=1",
            "+time=8",
            "+noall",
            "+comments",
            "+answer",
            host,
            kind,
        ],
        text=True,
        timeout=10,
    )
    if "status: NOERROR," not in out:
        raise ValueError("unsuccessful recursive answer")
    return [l.split()[-1] for l in out.splitlines() if l and not l.startswith(";")]


def main():
    catalog = yaml.safe_load(CATALOG.read_text())
    ip = catalog["replicas"][os.environ["SITE"]]["publicIP"]

    def probe(host):
        try:
            addresses = answer(host, "A")
            v6 = answer(host, "AAAA")
            if addresses != [ip] or v6:
                return host, "unexpected-dns"
            verdict = check(host, addresses[0])
            return host, verdict if answer(host, "A") == addresses else "changed-dns"
        except (ValueError, OSError, subprocess.SubprocessError):
            return host, "resolution-failed"

    with ThreadPoolExecutor(4) as pool:
        results = dict(pool.map(probe, questions(catalog)))
    print(json.dumps(results, sort_keys=True))
    return int(any(v != "matched" for v in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
