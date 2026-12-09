#!/usr/bin/env python3
"""Candidate fixed native exec: retain exclusive ownership independently of starter."""

import fcntl
import os
import stat
import sys
from pathlib import Path
from typing import cast

sys.path.insert(0, str(Path(__file__).resolve().parent))
from voter_native_start import BASE, allowed, secure_json


def launch() -> None:
    """Replace this process with the native transit binary as its sole lifetime owner."""
    owner = BASE / "port-owner/serving.lock"
    fd = os.open(owner, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        pin = cast(
            "dict[str, object]",
            secure_json(Path("/etc/homelab-vpn-transit/failover.json"))["direct_voter_gate"],
        )
        if (
            info.st_mode != stat.S_IFREG | 0o444
            or info.st_uid != 0
            or info.st_nlink != 1
            or (info.st_dev, info.st_ino) != (pin["owner_device"], pin["owner_inode"])
        ):
            refusal = "Wrong lifetime owner inode"
            raise RuntimeError(refusal)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not allowed() or not os.path.samestat(info, owner.lstat()):
            refusal = "Native transaction no longer admitted"
            raise RuntimeError(refusal)
        child_inherits_fd = True
        os.set_inheritable(fd, child_inherits_fd)
        binary = "/usr/local/libexec/xray-transit"
        os.execv(binary, [binary, "run", "-config", "/etc/homelab-vpn-transit/user.json"])
    finally:
        os.close(fd)


if __name__ == "__main__":
    launch()
