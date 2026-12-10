#!/usr/bin/env python3
"""Add only kuma.socrat to the existing authoritative renderer; zone refresh, no restart."""

import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
from types import ModuleType

CURRENT = Path("/usr/local/libexec/public_dns_zone.py")
ROOT = Path("/var/lib/homelab-public-web-dns")


def require(ok: object, message: str) -> None:
    """Execute require."""
    if not ok:
        raise RuntimeError(message)


def load(path: Path, name: str) -> ModuleType:
    """Execute load."""
    s = importlib.util.spec_from_file_location(name, path)
    if s is None or s.loader is None:
        failure = "renderer module is not loadable"
        raise RuntimeError(failure)
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m


def delta(old: ModuleType, new: ModuleType) -> None:
    """Execute delta."""
    for home, vps in [(True, True), (True, False), (False, True), (False, False)]:
        before = old.render(123, home, vps).splitlines()
        after = new.render(123, home, vps).splitlines()
        require(
            [x for x in after if not x.startswith("kuma.socrat IN A ")]
            == [x for x in before if not x.startswith("kuma.socrat IN A ")],
            "Unrelated DNS record change; stop",
        )
        require(
            [x for x in after if x.startswith("kuma.socrat IN A ")]
            == ["kuma.socrat IN A " + a for a in old.healthy_addresses(home, vps)],
            "Wrong new record",
        )


def main() -> None:
    """Execute main."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--approve-plan-hash")
    a = p.parse_args()
    if a.apply:
        retired = "Retired writer: use the commissioned CoreDNS role"
        raise SystemExit(retired)
    os.umask(0o077)
    proposed = ROOT / "proposed.py"
    for path in [CURRENT, proposed]:
        require(
            path.is_file()
            and not path.is_symlink()
            and path.stat().st_uid == 0
            and not path.stat().st_mode & 0o022,
            "Unsafe renderer",
        )
    require(
        ROOT.stat().st_uid == 0 and not ROOT.stat().st_mode & 0o077,
        "Unsafe state directory",
    )
    with (ROOT / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        require(not (ROOT / "uncertain.json").exists(), "Uncertain prior write; stop")
        old = CURRENT.read_bytes()
        new = proposed.read_bytes()
        oldmod = load(CURRENT, "old")
        newmod = load(proposed, "new")
        delta(oldmod, newmod)
        changed = old != new
        context = {
            "tool": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "before": hashlib.sha256(old).hexdigest(),
            "after": hashlib.sha256(new).hexdigest(),
            "name": "kuma.socrat",
        }
        digest = hashlib.sha256(json.dumps(context, sort_keys=True).encode()).hexdigest()
        print(
            json.dumps(
                {
                    "operations": int(changed),
                    "plan_hash": digest,
                    "applied": bool(a.apply and changed),
                }
            )
        )


if __name__ == "__main__":
    main()
