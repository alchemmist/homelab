#!/usr/bin/env python3
"""Remove host transport skb marks at the VXLAN pod boundary, not on VPN traffic."""

import argparse
import datetime
import ipaddress
import json
import os
import re
import subprocess
from pathlib import Path
from typing import cast

TABLE = "homelab_k3s_overlay_marks"
OWNER = "homelab:k3s-overlay-marks:v1"
REQUIRED_NET_VERSION = 4
MIN_POD_PREFIXLEN = 16

type _JSON = dict[str, object]


def _rows(doc: _JSON) -> list[_JSON]:
    """Return the ``nftables`` list from an nft JSON document."""
    return cast("list[_JSON]", doc.get("nftables", []))


def run(
    *args: str, stdin: str | None = None, ok: tuple[int, ...] = (0,)
) -> subprocess.CompletedProcess[str]:
    """Run the requested subprocess operation."""
    p = subprocess.run(args, input=stdin, text=True, capture_output=True, check=False)
    if p.returncode not in ok:
        msg = p.stderr.strip()
        raise RuntimeError(msg)
    return p


def rules(interface: str, cidr: str, *, exists: bool) -> str:
    """Perform the rules operation."""
    net = ipaddress.ip_network(cidr, strict=True)
    if (
        net.version != REQUIRED_NET_VERSION
        or not net.is_private
        or net.prefixlen < MIN_POD_PREFIXLEN
    ):
        msg = "Require a narrow private IPv4 pod network"
        raise ValueError(msg)
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,15}", interface):
        msg = "Invalid overlay interface"
        raise ValueError(msg)
    prefix = f"delete table inet {TABLE}\n" if exists else ""
    mark_rule = (
        f'  iifname "{interface}" ip saddr {net} ip daddr {net} '
        f'meta mark != 0 counter meta mark set 0 comment "{OWNER}"'
    )
    return (
        prefix
        + f"""table inet {TABLE} {{
 comment "{OWNER}"
 chain pod_ingress {{
  type filter hook prerouting priority -175; policy accept;
  {mark_rule}
 }}
}}
"""
    )


def desired(interface: str, cidr: str) -> list[_JSON]:
    """Perform the desired operation."""
    net = ipaddress.ip_network(cidr)

    def match(left: object, right: object, op: str = "==") -> _JSON:
        return {"match": {"op": op, "left": left, "right": right}}

    prefix = {"prefix": {"addr": str(net.network_address), "len": net.prefixlen}}
    expr = [
        match({"meta": {"key": "iifname"}}, interface),
        match({"payload": {"protocol": "ip", "field": "saddr"}}, prefix),
        match({"payload": {"protocol": "ip", "field": "daddr"}}, prefix),
        match({"meta": {"key": "mark"}}, 0, "!="),
        {"counter": {}},
        {"mangle": {"key": {"meta": {"key": "mark"}}, "value": 0}},
    ]
    return [
        {"table": {"family": "inet", "name": TABLE, "comment": OWNER}},
        {
            "chain": {
                "family": "inet",
                "table": TABLE,
                "name": "pod_ingress",
                "type": "filter",
                "hook": "prerouting",
                "prio": -175,
                "policy": "accept",
            }
        },
        {
            "rule": {
                "family": "inet",
                "table": TABLE,
                "chain": "pod_ingress",
                "expr": expr,
                "comment": OWNER,
            }
        },
    ]


def owned(doc: _JSON, text: str = "") -> bool:
    """Perform the owned operation.

    nft 1.0.6 omits table comments from JSON, but preserves them in
    text, so ownership falls back to the text dump.
    """
    table: dict[str, object] = next(
        (cast("_JSON", x["table"]) for x in _rows(doc) if "table" in x), {}
    )
    if "comment" in table:
        return bool(table["comment"] == OWNER)
    lines = text.splitlines()
    return len(lines) > 1 and lines[1].strip() == f'comment "{OWNER}"'


def normalize(doc: _JSON) -> list[object]:
    """Perform the normalize operation.

    Table comments are popped here only because ownership is
    verified separately by owned().
    """

    def clean(x: object) -> object:
        if isinstance(x, list):
            return [clean(v) for v in x]
        if isinstance(x, dict):
            return {k: ({} if k == "counter" else clean(v)) for k, v in x.items() if k != "handle"}
        return x

    result: list[object] = [clean(x) for x in _rows(doc) if "metainfo" not in x]
    for item in result:
        if isinstance(item, dict) and "table" in item:
            cast("dict[str, object]", item["table"]).pop("comment", None)
    return result


def main() -> None:
    """Run the command-line entry point.

    Absence is never inferred from a failed privileged read, the
    read-only nft --check syntax/capability probe runs even when
    already converged, and the owned table is deleted and recreated
    in one atomic netlink transaction.
    """
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--interface", default="flannel.1")
    p.add_argument("--pod-cidr", default="10.42.0.0/16")
    p.add_argument("--apply", action="store_true")
    args = p.parse_args()
    os.umask(0o077)
    tables = _rows(json.loads(run("nft", "-j", "list", "tables").stdout))
    exists = any(
        cast("_JSON", x.get("table", {})).get("name") == TABLE
        and cast("_JSON", x["table"]).get("family") == "inet"
        for x in tables
    )
    before: _JSON = (
        json.loads(run("nft", "-j", "list", "table", "inet", TABLE).stdout)
        if exists
        else {"nftables": []}
    )
    before_text = run("nft", "-s", "list", "table", "inet", TABLE).stdout if exists else ""
    if exists and not owned(before, before_text):
        msg = "Refusing to replace a foreign table"
        raise RuntimeError(msg)
    batch = rules(args.interface, args.pod_cidr, exists=exists)
    expected = normalize({"nftables": desired(args.interface, args.pod_cidr)})
    run("nft", "--check", "-f", "-", stdin=batch)
    needed = normalize(before) != expected
    if needed and args.apply:
        directory = Path("/var/lib/homelab-k3s-overlay-marks") / datetime.datetime.now(
            datetime.UTC
        ).strftime("%Y%m%dT%H%M%S.%fZ")
        directory.mkdir(mode=0o700, parents=True)
        (directory / "before.json").write_text(json.dumps(before, indent=2) + "\n")
        (directory / "before.nft").write_text(before_text)
        run("nft", "-f", "-", stdin=batch)
        after = json.loads(run("nft", "-j", "list", "table", "inet", TABLE).stdout)
        (directory / "after.json").write_text(json.dumps(after, indent=2) + "\n")
        if normalize(after) != expected:
            msg = "Post-write verification failed: stop and inspect; do not retry blindly"
            raise RuntimeError(msg)
    print(
        json.dumps(
            {
                "operations": int(needed),
                "changed": bool(needed and args.apply),
                "table": TABLE,
            }
        )
    )


if __name__ == "__main__":
    main()
