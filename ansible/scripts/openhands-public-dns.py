#!/usr/bin/env python3
"""Add only openhands.socrat to the existing authoritative renderer; zone refresh, no restart."""

import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
import subprocess
from pathlib import Path
from types import ModuleType

CURRENT = Path("/usr/local/libexec/public_dns_zone.py")
ROOT = Path("/var/lib/homelab-openhands-public-dns")


def require(ok: object, message: str) -> None:
    """Fail closed with the given refusal message."""
    if not ok:
        raise RuntimeError(message)


def load(path: Path, name: str) -> ModuleType:
    """Load one reviewed renderer module or refuse to continue."""
    require(path.is_file() and not path.is_symlink(), "Unsafe renderer")
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        msg = "Invalid DNS renderer: " + path.name
        raise RuntimeError(msg) from None
    try:
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except (
        ImportError,
        NameError,
        OSError,
        RuntimeError,
        SyntaxError,
        TypeError,
        ValueError,
    ):
        # Contain loader/renderer failures before any DNS write; other bugs fail with a traceback.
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


def delta(old: ModuleType, new: ModuleType) -> None:
    """Refuse any zone change beyond adding the single openhands record."""
    for home, vps in [(True, True), (True, False), (False, True), (False, False)]:
        before = old.render(123, home_up=home, vps_up=vps).splitlines()
        after = new.render(123, home_up=home, vps_up=vps).splitlines()
        require(
            [x for x in after if not x.startswith("openhands.socrat IN A ")]
            == [x for x in before if not x.startswith("openhands.socrat IN A ")],
            "Unrelated DNS record change; stop",
        )
        require(
            [x for x in after if x.startswith("openhands.socrat IN A ")]
            == [
                "openhands.socrat IN A " + a
                for a in old.healthy_addresses(home_up=home, vps_up=vps)
            ],
            "Wrong new record",
        )


def main() -> None:
    """Apply or print the plan for the single-record renderer swap."""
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
            "name": "openhands.socrat",
        }
        digest = hashlib.sha256(json.dumps(context, sort_keys=True).encode()).hexdigest()
        if a.apply and changed:
            require(a.approve_plan_hash == digest, "Fresh hash approval required")
            (ROOT / "before.py").write_bytes(old)
            (ROOT / "uncertain.json").write_text(json.dumps(context))
            temp = CURRENT.with_name("public_dns_zone.py.openhands-public.tmp")
            stage_renderer(temp, new)
            require(CURRENT.read_bytes() == old, "Concurrent renderer change; stop")
            temp.replace(CURRENT)
            subprocess.run(
                ["systemctl", "start", "public-dns-refresh.service"],
                check=True,
                capture_output=True,
            )
            result = subprocess.check_output(
                [
                    "knotc",
                    "zone-read",
                    "alchemmist.xyz",
                    "openhands.socrat.alchemmist.xyz.",
                    "A",
                ],
                text=True,
            )
            require(
                "A" in result.split()
                and any(
                    ip in result.split()
                    for ip in newmod.healthy_addresses(home_up=True, vps_up=True)
                ),
                "New authoritative record not confirmed",
            )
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
