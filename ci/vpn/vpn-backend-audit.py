#!/usr/bin/env python3
"""Preview/install an ACCEPT-only nft counter table for two raw VPN backends.

No reject/drop/NAT, no packet logging, no panel/SSH/WG/443 changes. Not a firewall
hardening completion receipt: client inventory is required before enforcing anything.
Ownership is recognized only as the complete exact counter policy —
including chain parameters, expressions and rule comments — because
nft 1.0.6 omits table comments in JSON. Ruleset reads keep permission
errors from masquerading as an absent table, and finalization is an
exact semantic validation, never an install or retry.
"""

import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
import socket
import subprocess
from collections.abc import Sequence
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "vpn_inventory", Path(__file__).with_name("vpn-hardening-inventory.py")
)
if spec is None or spec.loader is None:
    msg = "Inventory module is not loadable"
    raise RuntimeError(msg)
helpers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helpers)
TABLE = "homelab_xui_backend_audit"
OWNER = "homelab issue83 counter-only v1"
INTERFACES = ("lo", "wg-socrat", "cni0", "flannel.1", "nb-host")
PORTS = (12096, 32087)


def rules() -> str:
    """Return the asymmetric ACCEPT-only counter ruleset, byte-for-byte deterministic."""
    lines = [
        "table inet " + TABLE + " {",
        ' comment "' + OWNER + '"',
        " chain input {",
        "  type filter hook input priority -5; policy accept;",
    ]
    for port in PORTS:
        lines.extend(
            '  iifname "'
            + interface
            + '" tcp dport '
            + str(port)
            + ' counter comment "'
            + str(port)
            + ":"
            + interface
            + '"'
            for interface in INTERFACES
        )
        lines.append(
            "  iifname != { "
            + ", ".join('"' + x + '"' for x in INTERFACES)
            + " } tcp dport "
            + str(port)
            + ' counter comment "'
            + str(port)
            + ':other"'
        )
    return "\n".join([*lines, " }", "}"]) + "\n"


def stable(value: object) -> object:
    """Project volatile counters, handles and metainfo out of a json structure."""
    if isinstance(value, dict):
        return {
            k: stable(v)
            for k, v in value.items()
            if k not in ("packets", "bytes", "handle", "metainfo")
        }
    if isinstance(value, list):
        return [stable(x) for x in value if not (isinstance(x, dict) and "metainfo" in x)]
    return value


def run(args: Sequence[str], *, stdin: str | None = None) -> str:
    """Run one reviewed nft operation with bounded output; never publish failure output."""
    result = subprocess.run(
        args, input=stdin, check=False, capture_output=True, text=True, timeout=20
    )
    if result.returncode:
        msg = "nft operation failed; inspect private state"
        raise RuntimeError(msg)
    output: str = result.stdout
    return output


def expected_objects() -> list[dict[str, object]]:
    """Return the exact nftables JSON objects the counter policy must match."""
    objects: list[dict[str, object]] = [
        {"table": {"family": "inet", "name": TABLE}},
        {
            "chain": {
                "family": "inet",
                "table": TABLE,
                "name": "input",
                "type": "filter",
                "hook": "input",
                "prio": -5,
                "policy": "accept",
            }
        },
    ]
    for port in PORTS:
        for interface in (*INTERFACES, "other"):
            left = {"meta": {"key": "iifname"}}
            right = interface if interface != "other" else {"set": list(INTERFACES)}
            objects.append(
                {
                    "rule": {
                        "family": "inet",
                        "table": TABLE,
                        "chain": "input",
                        "comment": str(port) + ":" + interface,
                        "expr": [
                            {
                                "match": {
                                    "op": "==" if interface != "other" else "!=",
                                    "left": left,
                                    "right": right,
                                }
                            },
                            {
                                "match": {
                                    "op": "==",
                                    "left": {"payload": {"protocol": "tcp", "field": "dport"}},
                                    "right": port,
                                }
                            },
                            {"counter": {}},
                        ],
                    }
                }
            )
    return objects


def normalize(value: object) -> object:
    """Sort set members so nft JSON reordering cannot fake a policy change."""
    value = stable(value)
    if isinstance(value, dict):
        return {k: sorted(v) if k == "set" else normalize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [normalize(x) for x in value]
    return value


def validate_objects(selected: list[dict[str, object]]) -> None:
    """Recognize only the complete exact owned counter policy, nothing else."""
    copy = json.loads(json.dumps(selected))
    for item in copy:
        if "table" in item:
            comment = item["table"].pop("comment", None)
            if comment not in (None, OWNER):
                msg = "Unowned table comment"
                raise ValueError(msg)
    if normalize(copy) != normalize(expected_objects()):
        msg = "Existing table is not the exact owned counter policy"
        raise ValueError(msg)


def read_table() -> list[dict[str, object]] | None:
    """Read and validate the owned counter table, or None when absent.

    The ruleset is read so permission errors cannot masquerade as an
    absent table.
    """
    data = json.loads(run(["nft", "-j", "list", "ruleset"]))["nftables"]
    selected: list[dict[str, object]] = [
        item
        for item in data
        if any(
            isinstance(obj, dict)
            and obj.get("family") == "inet"
            and (obj.get("table") == TABLE or (kind == "table" and obj.get("name") == TABLE))
            for kind, obj in item.items()
        )
    ]
    if not selected:
        return None
    tables = [x["table"] for x in selected if "table" in x]
    if len(tables) != 1:
        msg = "Unowned existing table; refusing modification"
        raise ValueError(msg)
    validate_objects(selected)
    return selected


def plan(current: object) -> dict[str, object]:
    """Publish the exact intended counter observation change without applying it."""
    return {
        "table": TABLE,
        "policy": "accept",
        "ports": list(PORTS),
        "rules_sha256": hashlib.sha256(rules().encode()).hexdigest(),
        "before_sha256": helpers.digest(stable(current)),
        "packet_logging": False,
        "enforcement": False,
    }


def apply(approval: str, state: Path) -> dict[str, object]:
    """Apply the approved counter table exactly once, leaving private receipts."""
    if socket.gethostname() != "socrat-2" or os.geteuid() != 0:
        msg = "Apply requires root on socrat-2"
        raise ValueError(msg)
    directory = helpers.private_directory(state)
    fd = os.open(directory / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if any(p.name != "lock" for p in directory.iterdir()):
            msg = "State exists; inspect receipts instead of replaying"
            raise ValueError(msg)
        before = read_table()
        if before is not None:
            msg = "Counter table already exists; do not reset observations"
            raise ValueError(msg)
        desired = plan(before)
        if approval != helpers.digest(desired):
            msg = "Fresh exact plan hash required"
            raise ValueError(msg)
        batch = rules()
        run(["nft", "--check", "-f", "-"], stdin=batch)
        if stable(read_table()) != stable(before):
            msg = "Table changed before apply"
            raise ValueError(msg)
        helpers.save(directory / "before.json", before)
        helpers.save(directory / "uncertain.json", {"plan_sha256": approval})
        run(["nft", "-f", "-"], stdin=batch)
        after = read_table()
        if after is None or len([x for x in after if "rule" in x]) != len(PORTS) * (
            len(INTERFACES) + 1
        ):
            msg = "Unexpected readback; inspect uncertain state"
            raise RuntimeError(msg)
        helpers.save(directory / "after.json", after)
        helpers.save(directory / "receipt.json", {**desired, "installed": True})
        (directory / "uncertain.json").unlink()
        return {**desired, "installed": True}


def finalize_readback(approval: str, state: Path) -> dict[str, object]:
    """Finalize an interrupted apply from its private readback markers, never retry.

    The final readback is an exact semantic validation, never an
    install or retry.
    """
    if socket.gethostname() != "socrat-2" or os.geteuid() != 0:
        msg = "Finalization requires root on socrat-2"
        raise ValueError(msg)
    directory = helpers.private_directory(state)
    fd = os.open(directory / "lock", os.O_RDWR | os.O_NOFOLLOW)
    with os.fdopen(fd, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        marker = json.loads(helpers.check_path(directory / "uncertain.json").read_text())
        before = json.loads(helpers.check_path(directory / "before.json").read_text())
        if (
            before is not None
            or marker["plan_sha256"] != approval
            or helpers.digest(plan(before)) != approval
        ):
            msg = "Original empty preimage and exact interrupted approval required"
            raise ValueError(msg)
        after = read_table()
        if after is None:
            msg = "No completed table to finalize"
            raise ValueError(msg)
        helpers.save(directory / "after.json", after)
        receipt = {
            **plan(before),
            "installed": True,
            "readback_finalized": True,
            "remote_writes": 0,
        }
        helpers.save(directory / "receipt.json", receipt)
        (directory / "uncertain.json").unlink()
        return receipt


def main() -> None:
    """Dispatch the mutually exclusive reviewed modes, refusing ambiguous combinations."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--finalize-readback", action="store_true")
    parser.add_argument("--approve-plan-hash")
    parser.add_argument("--state", type=Path)
    parser.add_argument("--observe", action="store_true", help="Read existing counters, no writes")
    parser.add_argument("--render", action="store_true", help="Offline rules only; no nft call")
    args = parser.parse_args()
    if args.finalize_readback:
        if (
            not args.state
            or not args.approve_plan_hash
            or args.apply
            or args.render
            or args.observe
        ):
            parser.error("Readback-only finalization needs state/hash and no other mode")
        print(helpers.canonical(finalize_readback(args.approve_plan_hash, args.state)))
    elif args.render:
        if args.apply or args.observe:
            parser.error("Render cannot be combined with apply/observe")
        print(rules(), end="")
    elif args.apply:
        if not args.state or not args.approve_plan_hash or args.observe:
            parser.error("Apply requires private state and exact approval, without observe")
        print(helpers.canonical(apply(args.approve_plan_hash, args.state)))
    else:
        current = read_table()
        if args.observe:
            print(helpers.canonical(current))
        else:
            desired = plan(current)
            print(helpers.canonical({**desired, "plan_sha256": helpers.digest(desired)}))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, ImportError, subprocess.SubprocessError):
        msg = "Counter audit stopped; no automatic retry/rollback. Inspect private receipts."
        raise SystemExit(msg) from None
