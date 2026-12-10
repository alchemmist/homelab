"""Atomically retain last-known decisions when no site passes for an owner."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from tools.public_web_dns.round import ROOT, choose

if __name__ == "__main__":
    out = Path.home() / ".local/share/web-priority/sites.json"
    previous = json.loads(out.read_text()) if out.exists() else {}
    owners = yaml.safe_load(
        (ROOT / "ansible/inventory/group_vars/public_zone_writers.yml").read_text()
    )["public_dns_self_ip_owners"]
    with ThreadPoolExecutor(5) as pool:
        for owner, site in pool.map(choose, owners):
            if site is not None:
                previous[owner] = site
            else:
                print(f"{owner}: no matched entrance", flush=True)
    if set(previous) != set(owners):
        msg = "Incomplete baseline; not publishing"
        raise SystemExit(msg)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(previous, sort_keys=True))
    tmp.replace(out)
