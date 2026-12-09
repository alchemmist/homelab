#!/usr/bin/env python3
"""Change only node5's peer1 endpoint, without wg-quick/network restarts.

Private config preimage remains root-only on node5. Never emit config/key data.
"""

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

PEER = "b2yWaBu06tk67Tx1N1SUktl0DntkcnKU36tIKLiqM0c="
DIRECT = "109.173.40.247:51831"
RELAY = "10.250.0.1:51835"
PRIVATE_MODE = 0o600
CONFIG = Path("/etc/wireguard/wg-socrat.conf")
BACKUP = Path("/root/.local/state/homelab-wg15-relay-20261116")


def replace_endpoint(text: str, target: str) -> str:
    """Preserve every other byte; refuse unknown or ambiguous peer state."""
    parts = re.split(r"(?m)(?=^\[Peer\]\s*$)", text)
    found = 0
    for i, part in enumerate(parts):
        keys = re.findall(r"(?m)^PublicKey[ \t]*=[ \t]*(\S+)[ \t]*$", part)
        if PEER not in keys:
            continue
        if keys != [PEER]:
            msg = "Ambiguous peer block"
            raise ValueError(msg)
        matches = list(re.finditer(r"(?m)^(Endpoint[ \t]*=[ \t]*)(\S+)([ \t]*)$", part))
        if len(matches) != 1 or matches[0].group(2) not in (DIRECT, RELAY):
            msg = "Unknown or ambiguous endpoint preimage"
            raise ValueError(msg)
        m = matches[0]
        parts[i] = part[: m.start(2)] + target + part[m.end(2) :]
        found += 1
    if found != 1:
        msg = "Expected exactly one peer1 block"
        raise ValueError(msg)
    return "".join(parts)


def wg(*args: str) -> str:
    """Run one wireguard CLI query and return its trimmed output."""
    return subprocess.check_output(["wg", *args], text=True).strip()


def runtime_endpoints() -> dict[str, str]:
    """Return the current runtime peer endpoints keyed by public key."""
    result: dict[str, str] = {}
    for line in wg("show", "wg-socrat", "endpoints").splitlines():
        key, endpoint = line.split()
        result[key] = endpoint
    return result


def atomic_write(data: bytes) -> None:
    """Replace the config atomically while keeping the root-only mode."""
    fd, name = tempfile.mkstemp(prefix=".homelab-wg15-", dir=CONFIG.parent)
    staged = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        staged.chmod(PRIVATE_MODE)
        staged.replace(CONFIG)
        directory = os.open(CONFIG.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if staged.exists():
            staged.unlink()


def load_reviewed_config() -> bytes:
    """Read the config after asserting root ownership, mode and the node5 host."""
    if os.geteuid() != 0:
        msg = "Root required, not a setuid helper"
        raise RuntimeError(msg)
    st = CONFIG.stat()
    if st.st_uid != 0 or stat.S_IMODE(st.st_mode) != PRIVATE_MODE:
        msg = "Unexpected config ownership/mode"
        raise RuntimeError(msg)
    original = CONFIG.read_bytes()
    text = original.decode("utf-8")
    if re.search(r"(?mi)^SaveConfig\s*=\s*true\s*$", text):
        msg = "SaveConfig would override reviewed endpoint"
        raise RuntimeError(msg)
    addresses = json.loads(
        subprocess.check_output(["ip", "-j", "-4", "addr", "show", "dev", "wg-socrat"])
    )
    if "10.250.0.41" not in [a["local"] for d in addresses for a in d["addr_info"]]:
        msg = "This command is restricted to node5"
        raise RuntimeError(msg)
    return original


def backup_direct_preimage(mode: str, text: str, original: bytes) -> None:
    """Store the reviewed direct-endpoint preimage once before the first apply."""
    BACKUP.mkdir(parents=True, mode=0o700, exist_ok=True)
    BACKUP.chmod(0o700)
    preimage = BACKUP / "wg-socrat-before-private.conf"
    if mode == "apply" and not preimage.exists():
        if replace_endpoint(text, DIRECT).encode() != original:
            msg = "Missing original direct preimage"
            raise RuntimeError(msg)
        with preimage.open("xb") as stream:
            preimage.chmod(PRIVATE_MODE)
            stream.write(original)
            stream.flush()
            os.fsync(stream.fileno())


def settle_endpoint(target: str, allowed_before: str) -> None:
    """Set the peer endpoint and confirm the authenticated path settles.

    The symmetric authenticated path is established so peer
    roaming cannot silently leave the far end pointing at the
    previous transport.
    """
    wg("set", "wg-socrat", "peer", PEER, "endpoint", target)
    for _attempt in range(3):
        subprocess.run(
            ["ping", "-n", "-c", "10", "-i", "0.2", "-W", "1", "10.250.0.3"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=8,
            check=False,
        )
        if runtime_endpoints()[PEER] == target:
            break
        wg("set", "wg-socrat", "peer", PEER, "endpoint", target)
    else:
        msg = "Authenticated path did not settle on target"
        raise RuntimeError(msg)
    if wg("show", "wg-socrat", "allowed-ips") != allowed_before:
        msg = "Unexpected concurrent peer/AllowedIPs change"
        raise RuntimeError(msg)


def main() -> None:
    """Apply or roll back the reviewed node5 peer1 endpoint."""
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["apply", "rollback"])
    args = parser.parse_args()
    target = RELAY if args.mode == "apply" else DIRECT
    original = load_reviewed_config()
    text = original.decode("utf-8")
    changed = replace_endpoint(text, target).encode("utf-8")
    allowed_before = wg("show", "wg-socrat", "allowed-ips")
    current = runtime_endpoints()[PEER]
    if current not in (DIRECT, RELAY):
        msg = "Unreviewed runtime peer endpoint"
        raise RuntimeError(msg)
    backup_direct_preimage(args.mode, text, original)
    if changed != original:
        atomic_write(changed)
    try:
        settle_endpoint(target, allowed_before)
    except Exception:
        atomic_write(original)
        wg("set", "wg-socrat", "peer", PEER, "endpoint", current)
        raise
    print(
        json.dumps(
            {
                "mode": args.mode,
                "endpoint": target,
                "configChanged": original != changed,
                "otherConfigBytesPreserved": True,
                "allowedIPsUnchanged": True,
                "beforeSHA256": hashlib.sha256(original).hexdigest(),
                "afterSHA256": hashlib.sha256(changed).hexdigest(),
            }
        )
    )


if __name__ == "__main__":
    main()
