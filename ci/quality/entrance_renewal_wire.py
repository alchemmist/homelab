"""Observe trusted TLS leaves without API access, issuer calls or private keys."""

import argparse
import json
import re
import ssl
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from ci.quality.public_tls_wire import wire
from ci.quality.public_web_catalog import CATALOG

HISTORICAL_BASE = Path("docs/records/handoffs/public-entrance-revision-1.json")
BASE = HISTORICAL_BASE.with_name("public-entrance-syncthing-retirement.json")


def evaluate(before, sites, observed):
    if set(observed) != set(before) or not sites:
        raise ValueError("incomplete name/site inventory")
    result, groups = {}, {}
    for name, old in before.items():
        row = observed[name]
        if set(row) != set(sites):
            raise ValueError("missing site observation")
        values = set(row.values())
        if None in values:
            verdict = "unobserved"
        elif len(values) != 1:
            verdict = "different-across-sites"
        else:
            leaf = next(iter(values))
            verdict = "baseline" if leaf == old["leaf"] else "changed"
            groups.setdefault(old["uid"], {}).setdefault(leaf, []).append(name)
        result[name] = verdict
    for group in groups.values():
        if len(group) > 1:
            for names in group.values():
                for name in names:
                    result[name] = "split-certificate-group"
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--require-change", action="store_true")
    a = p.parse_args()
    catalog = yaml.safe_load(CATALOG.read_text())
    before = json.loads(BASE.read_text())
    names = {
        h
        for rows in catalog["hosts"].values()
        for h, r in rows.items()
        if r["dns"] == "managed"
    }
    if names != set(before):
        raise ValueError("catalog differs from baseline")
    sites = {k: v["publicIP"] for k, v in catalog["replicas"].items()}
    ctx = ssl.create_default_context()

    def observe(pair):
        h, site = pair
        return h, site, wire(h, sites[site], timeout=5, context=ctx)

    observed = {h: {} for h in sorted(names)}
    failures = {}
    with ThreadPoolExecutor(max_workers=5) as workers:
        for h, site, outcome in workers.map(
            observe, [(h, s) for h in sorted(names) for s in sites]
        ):
            if re.fullmatch(r"[0-9a-f]{64}", outcome):
                observed[h][site] = outcome
            else:
                observed[h][site] = None
                failures.setdefault(h, {})[site] = outcome
    verdict = evaluate(before, sites, observed)
    print(json.dumps({"publicLeaves": observed, "verdict": verdict, "wireFailures": failures}, sort_keys=True))
    allowed = {"changed"} if a.require_change else {"baseline", "changed"}
    return int(not set(verdict.values()) <= allowed)


if __name__ == "__main__":
    raise SystemExit(main())
