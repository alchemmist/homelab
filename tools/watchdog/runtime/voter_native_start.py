#!/usr/bin/env python3
"""Preflight only: a passed condition cannot fence an already queued systemd job."""

import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import cast

sys.path.insert(0, str(Path(__file__).resolve().parent))

from direct_sockets import parent_owns_barrier

BASE = Path("/var/lib/homelab-vpn-transit")
MAX_TRANSACTION_BYTES = 65536


def secure_json(path: Path) -> dict[str, object]:
    """Read one root-owned, non-writable, unlinked transaction JSON file."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd) as stream:
        info = os.fstat(fd)
        if not (
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 0
            and not info.st_mode & 0o022
            and info.st_nlink == 1
            and info.st_size < MAX_TRANSACTION_BYTES
        ):
            refusal = "unsafe transaction file"
            raise ValueError(refusal)
        return cast("dict[str, object]", json.load(stream))


def allowed() -> bool:
    """Decide whether the queued voter systemd job is still allowed to fire.

    The marker generation, boot id and pilot pid must still name the
    exact native start transaction, the admission lock must remain the
    reviewed immutable lock file, and the barrier must still be owned
    by that pilot.
    """
    state = secure_json(BASE / "relay-failover/state.json")
    marker = secure_json(BASE / "relay-failover/fallback.active")
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    generation = state.get("voter_generation")
    pid = state.get("voter_start_pid")
    if not (
        state.get("mode") == "voter-starting-native"
        and state.get("voter_boot") == marker.get("boot") == boot
        and isinstance(generation, str)
        and re.fullmatch("[a-f0-9]{32}", generation)
        and marker.get("generation") == generation
        and type(pid) is int
        and pid > 1
    ):
        return False
    owner = BASE / "port-owner"
    policy = cast(
        "dict[str, object]",
        secure_json(Path("/etc/homelab-vpn-transit/failover.json"))["direct_voter_gate"],
    )
    st = (owner / "admission.lock").lstat()
    return (
        st.st_mode == stat.S_IFREG | 0o444
        and st.st_uid == 0
        and st.st_nlink == 1
        and (st.st_dev, st.st_ino) == (policy["device"], policy["inode"])
        and not any(os.path.lexists(owner / name) for name in ("direct", "cluster"))
        and parent_owns_barrier(
            Path("/proc/locks").read_text().splitlines(), pid, st.st_dev, st.st_ino
        )
    )


if __name__ == "__main__":
    try:
        ok = allowed()
    except (OSError, ValueError, TypeError, KeyError):
        ok = False
    raise SystemExit(0 if ok else 1)
