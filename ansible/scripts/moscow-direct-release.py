#!/usr/bin/env python3
"""Install the reviewed direct-owner update. Never switch traffic or run a tick."""

import argparse
import fcntl
import hashlib
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

OLD = Path("/usr/local/lib/homelab-watchdog-923148527")
NEW = OLD.with_name("homelab-watchdog-6531d9e8e")
LINK = Path("/usr/local/bin/homelab-watchdog")
ROOT = Path("/var/lib/homelab-vpn-transit/relay-failover")
BEFORE = "62f2a221ff3b121a9b052f08ae307d3b3545c6bbf4de1499016417d75449b53b"
AFTER = "cf7aea3a55f491dd21a848ef83e4d6544a1ee9d0187fe47d30c7cfe122e87896"


def require(ok: object, message: str) -> None:
    """Abort unless the reviewed release precondition holds."""
    if not ok:
        raise RuntimeError(message)


def checked(path: Path, expected: str) -> bytes:
    """Return the reviewed file after verifying its pinned digest."""
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() == expected, "controller digest mismatch")
    return data


def publish(link: Path, target: Path) -> None:
    """Atomically point the entrypoint link at the target with a directory fsync."""
    tmp = link.with_name(link.name + ".direct-release-next")
    tmp.symlink_to(target)
    tmp.replace(link)
    fd = os.open(link.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def switch(link: Path, old: Path, new: Path, verify: Callable[[Path], bytes]) -> None:
    """Swap the entrypoint link while re-verifying the live socket owner."""
    require(link.is_symlink() and link.resolve(strict=True) == old, "entrypoint drift")
    owner = verify(old)
    require(verify(new) == owner, "candidate owner mismatch")
    try:
        publish(link, new)
        require(verify(link.resolve(strict=True)) == owner, "post-install owner mismatch")
    except BaseException:
        if link.resolve(strict=True) == new:
            publish(link, old)
            require(verify(old) == owner, "inspect owner after link rollback")
        raise


def verify(cli: Path) -> bytes:
    """Through the candidate CLI only, report the live direct-owner sandbox id.

    The caller already holds relay's flock; do not recurse via its
    locked CLI.
    """
    script = """import sys,os,re
sys.path.insert(0,sys.argv[1]); import relay
c=relay.Controller(); c.prerequisites()
if (c.state.get('mode')!='kubernetes' or not c.direct_owner() or
    os.path.lexists(c.marker) or os.path.lexists(c.permit) or
    not c.direct_permit.is_file() or c.direct_permit.is_symlink()): raise RuntimeError('not direct')
r=c.hostport_status(); sid=r['verified_direct_owner']
probe=r['public_vpn_probe']
witness=re.fullmatch('[0-9a-f]{64}',sid)
if not witness or probe['http_status']!=101: raise RuntimeError('bad owner')
print(sid)"""
    candidate_command = [sys.executable, "-IB", "-c", script, str(cli.parent / "runtime")]
    return subprocess.check_output(candidate_command, timeout=85).strip()


def main() -> None:
    """Install the reviewed direct-owner watchdog update without switching traffic."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    require(
        os.geteuid() == 0 and os.uname().nodename == "socrat-4",
        "wrong host or privilege",
    )
    data = checked(args.candidate, AFTER)
    with (ROOT / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(
            LINK.resolve(strict=True) == OLD / "watchdog" and not os.path.lexists(NEW),
            "release drift or prior attempt",
        )
        checked(OLD / "runtime/relay.py", BEFORE)
        subprocess.run(
            ["systemctl", "is-active", "--quiet", "homelab-vpn-transit-watchdog.timer"],
            check=True,
        )
        if not args.apply:
            verify(OLD / "watchdog")
            print("direct baseline verified; no change")
            return
        shutil.copytree(
            OLD,
            NEW,
            symlinks=True,
            ignore=shutil.ignore_patterns("__pycache__", "SHA256-direct"),
        )
        out = NEW / "runtime/relay.py"
        require(not out.is_symlink(), "unexpected relay link")
        with out.open("wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        checked(out, AFTER)
        switch(LINK, OLD / "watchdog", NEW / "watchdog", verify)
        print("direct release installed; same live socket owner")


if __name__ == "__main__":
    main()
