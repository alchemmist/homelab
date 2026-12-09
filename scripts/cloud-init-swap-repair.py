#!/usr/bin/env python3
"""Guarded Moscow-only repair of repeated provider swap initialization.

Never run dd/mkswap/swapon/swapoff or replay all cloud-init stages. Existing
systemd/fstab owns swap activation. Receipts are private and one-shot.
"""

import argparse
import hashlib
import json
import os
import socket
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import cast

EXPECTED = [
    "dd if=/dev/zero of=/swap.img bs=1MiB count=512",
    "mkswap /swap.img",
    "chmod 0600 /swap.img",
    "swapon /swap.img",
]
OVERRIDE = (
    "# Managed by homelab: existing swap is activated by fstab/systemd.\n"
    "# Never recreate or reformat an active swap file at boot.\n"
    "bootcmd: []\n"
)
DEST = Path("/etc/cloud/cloud.cfg.d/99-homelab-preserve-swap.cfg")
RECEIPT = Path("/var/lib/homelab-recovery/20261114-cloud-init-swap")


def require(condition: object, message: str) -> None:
    """Raise an error when a required condition is not met."""
    if not condition:
        raise RuntimeError(message)


def validate(
    base: Mapping[str, object],
    others: "list[object]",
    swaps: str,
    fstab: str,
    size: int,
) -> None:
    """Validate the provider bootcmd, active swap and fstab contract."""
    require(base.get("bootcmd") == EXPECTED, "Provider bootcmd differs; refuse")
    owner_maps = cast("list[dict[str, object]]", others)
    require(not any("bootcmd" in d for d in owner_maps), "Another bootcmd owner exists")
    rows = [line.split() for line in swaps.splitlines()[1:] if line.strip()]
    require(any(r[0] == "/swap.img" and r[1] == "file" for r in rows), "Swap is not active")
    entries = [
        line.split()
        for line in fstab.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    matching = [r for r in entries if r[0] == "/swap.img"]
    require(
        bool(matching)
        and all(r == ["/swap.img", "none", "swap", "sw", "0", "0"] for r in matching),
        "Persistent swap definition differs",
    )
    require(size == 512 * 1024 * 1024, "Unexpected swap file size")


def command(argv: "list[str]") -> str:
    """Run one reviewed command and return its captured stdout."""
    return subprocess.run(argv, check=True, capture_output=True, text=True).stdout


def atomic(path: Path, text: str, mode: int) -> None:
    """Write one file durably via the same-directory temporary and rename."""
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    tmp_path = Path(tmp)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        tmp_path.replace(path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


def main() -> None:
    """Run the command-line entry point.

    yaml is imported inside main as an existing cloud-init dependency
    on the target, not pip on production. Instance user-data can
    override system configuration, so any competing bootcmd is
    refused. Validation covers only the corrected module — no
    networking, user/password, SSH or final stages — and afterwards
    only stale systemd service failed flags are reset.
    """
    import yaml

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    require(os.geteuid() == 0 and socket.gethostname() == "socrat-4", "Moscow root only")
    require(
        not DEST.exists() and not RECEIPT.exists(),
        "Existing attempt; inspect receipt, do not replay",
    )
    base_path = Path("/etc/cloud/cloud.cfg")
    raw = base_path.read_text()
    others = [yaml.safe_load(p.read_text()) or {} for p in DEST.parent.glob("*.cfg")]
    for name in ["user-data.txt", "cloud-config.txt"]:
        p = Path("/var/lib/cloud/instance") / name
        if p.exists():
            try:
                data = yaml.safe_load(p.read_text())
            except yaml.YAMLError as exc:
                msg = "Instance configuration is not a simple mapping"
                raise RuntimeError(msg) from exc
            if isinstance(data, dict):
                others.append(data)
    before_stat = Path("/swap.img").stat()
    fstab = Path("/etc/fstab").read_text()
    validate(
        yaml.safe_load(raw),
        others,
        Path("/proc/swaps").read_text(),
        fstab,
        before_stat.st_size,
    )
    before = {
        "base_sha256": hashlib.sha256(raw.encode()).hexdigest(),
        "fstab_sha256": hashlib.sha256(fstab.encode()).hexdigest(),
        "swap_inode": before_stat.st_ino,
        "swap_mtime_ns": before_stat.st_mtime_ns,
        "swap_bytes": before_stat.st_size,
    }
    require(
        command(["systemctl", "is-active", "swap.img.swap"]).strip() == "active",
        "Swap unit inactive",
    )
    if not args.apply:
        print(json.dumps({"preflight": "accepted", "changes": [str(DEST)], "before": before}))
        return
    RECEIPT.mkdir(parents=True, mode=0o700)
    RECEIPT.chmod(0o700)
    atomic(RECEIPT / "before.json", json.dumps(before, indent=2), 0o600)
    atomic(RECEIPT / "provider-cloud.cfg.private", raw, 0o600)
    atomic(
        RECEIPT / "intent.json",
        json.dumps({"override": str(DEST), "content": OVERRIDE}),
        0o600,
    )
    atomic(DEST, OVERRIDE, 0o644)
    result = subprocess.run(
        ["cloud-init", "single", "--name", "bootcmd", "--frequency", "always"],
        capture_output=True,
        text=True,
        check=False,
    )
    atomic(RECEIPT / "module.private.log", result.stdout + result.stderr, 0o600)
    require(
        result.returncode == 0,
        "Corrected module failed; inspect private receipt; states not reset",
    )
    after = Path("/swap.img").stat()
    require(
        (after.st_ino, after.st_mtime_ns, after.st_size)
        == (before_stat.st_ino, before_stat.st_mtime_ns, before_stat.st_size),
        "Swap file changed",
    )
    require(
        Path("/etc/fstab").read_text() == fstab and base_path.read_text() == raw,
        "Base configuration drift",
    )
    require("/swap.img" in Path("/proc/swaps").read_text(), "Swap no longer active")
    command(
        [
            "systemctl",
            "reset-failed",
            "cloud-init-main.service",
            "cloud-init-network.service",
        ]
    )
    for unit in ["cloud-init-main.service", "cloud-init-network.service"]:
        require(
            command(["systemctl", "show", unit, "-p", "ActiveState", "--value"]).strip()
            != "failed",
            "Failed unit state persists",
        )
    atomic(
        RECEIPT / "accepted.json",
        json.dumps(
            {
                "module_exit": 0,
                "swap_preserved": True,
                "fstab_preserved": True,
                "base_preserved": True,
                "historical_cloud_init_result_retained": True,
            }
        ),
        0o600,
    )
    print(
        json.dumps(
            {
                "applied": True,
                "module_exit": 0,
                "swap_preserved": True,
                "historical_result_retained": True,
                "receipt": str(RECEIPT),
            }
        )
    )


if __name__ == "__main__":
    main()
