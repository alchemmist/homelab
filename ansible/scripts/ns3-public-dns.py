#!/usr/bin/env python3
"""Add only ns3 NS/glue A to the existing authoritative renderer; zone refresh, no restart."""

import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from importlib.abc import Loader
    from importlib.machinery import ModuleSpec
    from types import ModuleType

CURRENT = Path("/usr/local/libexec/public_dns_zone.py")
ROOT = Path("/var/lib/homelab-ns3-public-dns")


def require(ok: object, message: str) -> None:
    """Stop the run when an integrity precondition does not hold."""
    if not ok:
        raise RuntimeError(message)


def load(path: Path, name: str) -> "ModuleType":
    """Load one reviewed renderer module from disk."""
    require(path.is_file() and not path.is_symlink(), "Unsafe renderer")

    def invalid_renderer() -> None:
        stop = "Invalid renderer module"
        raise RuntimeError(stop)

    try:
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None:
            invalid_renderer()
        loader = cast("ModuleSpec", spec).loader
        if loader is None:
            invalid_renderer()
        module = importlib.util.module_from_spec(cast("ModuleSpec", spec))
        cast("Loader", loader).exec_module(module)
    except (
        ImportError,
        SyntaxError,
        AttributeError,
        RuntimeError,
        OSError,
        ValueError,
        TypeError,
        KeyError,
    ):
        raise RuntimeError("Invalid DNS renderer: " + path.name) from None
    return module


def stage_renderer(path: Path, content: bytes) -> None:
    """Create a new inode exclusively; never follow/overwrite an existing path."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        msg = "Unexpected temporary renderer"
        raise RuntimeError(msg) from None
    with os.fdopen(fd, "wb") as stream:
        stream.write(content)
        stream.flush()
        os.fchmod(stream.fileno(), 0o755)
        os.fsync(stream.fileno())


ADDED = ["@ IN NS ns3.alchemmist.xyz.", "ns3 IN A 91.189.82.238"]


def delta(old: "ModuleType", new: "ModuleType") -> None:
    """Compare staged renderings so only reviewed ns3 records change."""
    for home, vps in [(True, True), (True, False), (False, True), (False, False)]:
        before = old.render(123, home, vps).splitlines()
        after = new.render(123, home, vps).splitlines()
        require(
            [x for x in after if x not in ADDED] == [x for x in before if x not in ADDED],
            "Unrelated DNS record change; stop",
        )
        require(all(after.count(x) == 1 for x in ADDED), "Wrong ns3 records")
        require(all(before.count(x) in (0, 1) for x in ADDED), "Duplicate prior ns3")
        require(
            not any("ns3" in x for x in before + after if x not in ADDED),
            "Unexpected ns3 record; stop",
        )


def main() -> None:
    """Stage and optionally apply the reviewed ns3 renderer update."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--approve-plan-hash")
    a = p.parse_args()
    if a.apply and Path("/etc/public-coredns/Corefile").exists():
        raise SystemExit("Historical Knot renderer mutation is retired on CoreDNS writers")
    os.umask(0o077)
    require(
        ROOT.is_dir()
        and not ROOT.is_symlink()
        and ROOT.stat().st_uid == 0
        and not ROOT.stat().st_mode & 0o077,
        "Unsafe state directory",
    )
    proposed = ROOT / "proposed.py"
    # Public renderer is intentionally 0755; non-owner writes, not reads/exec,
    # violate integrity. importlib does not apply Unix setuid/setgid semantics.
    for path in [CURRENT, proposed]:
        require(
            path.is_file()
            and not path.is_symlink()
            and path.stat().st_uid == 0
            and not path.stat().st_mode & 0o022,
            "Unsafe renderer",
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
            "name": "ns3.alchemmist.xyz",
        }
        digest = hashlib.sha256(json.dumps(context, sort_keys=True).encode()).hexdigest()
        if a.apply and changed:
            require(a.approve_plan_hash == digest, "Fresh hash approval required")
            (ROOT / "before.py").write_bytes(old)
            (ROOT / "uncertain.json").write_text(json.dumps(context))
            temp = CURRENT.with_name("public_dns_zone.py.ns3-public.tmp")
            stage_renderer(temp, new)
            temp.replace(CURRENT)
            subprocess.run(
                ["systemctl", "start", "public-dns-refresh.service"],
                check=True,
                capture_output=True,
            )
            for owner, rrtype, expected in [
                ("alchemmist.xyz.", "NS", "ns3.alchemmist.xyz."),
                ("ns3.alchemmist.xyz.", "A", "91.189.82.238"),
            ]:
                result = subprocess.check_output(
                    ["knotc", "zone-read", "alchemmist.xyz", owner, rrtype], text=True
                )
                require(expected in result.split(), "New authoritative record not confirmed")
            (ROOT / "after.json").write_text(
                json.dumps({"renderer_sha256": context["after"], "zone_read_confirmed": True})
            )
            (ROOT / "uncertain.json").unlink()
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
    try:
        main()
    except RuntimeError as error:
        raise SystemExit("STOP: " + str(error)) from None
