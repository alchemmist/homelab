"""Read-only evidence for Moscow CNI portmap; socket binds are a separate gate."""

import argparse
import ipaddress
import json
import re
import shlex
import subprocess

PUBLIC = "91.189.82.238"
BINDINGS = {
    ("tcp", 80): 8080,
    ("tcp", 443): 10443,
    ("udp", 443): 8443,
    **{("tcp", p): p for p in (32053, 32083, 32084)},
    **{("udp", p): p for p in (32085, 32086)},
}


def value(row, key):
    if row.count(key) != 1:
        raise ValueError(f"expected one {key}")
    return row[row.index(key) + 1]


def verify(tables, sandbox=None, pod=None, *, public=PUBLIC, bindings=BINDINGS):
    """Reject partial/duplicate, wildcard and orphaned mappings; inspect both backends."""
    address = ipaddress.IPv4Address(public)
    if sandbox is not None and not re.fullmatch("[a-f0-9]{64}", sandbox):
        raise ValueError("bad sandbox")
    if (pod is None) != (sandbox is None):
        raise ValueError("incomplete owner")
    if pod is not None:
        ipaddress.IPv4Address(pod)
    found = {}
    for table in tables:
        raw = table.splitlines()
        if raw and ("*nat" not in raw or "COMMIT" not in raw):
            raise ValueError("incomplete nat snapshot")
        rows = [shlex.split(line) for line in raw if line.startswith("-A ")]
        for row in rows:
            if not row[1].startswith("CNI-DN-") or value(row, "-j") != "DNAT":
                continue
            if "-d" in row and address not in ipaddress.ip_network(
                value(row, "-d"), strict=False
            ):
                continue
            key = (value(row, "-p"), int(value(row, "--dport")))
            if key not in bindings:
                continue
            if sandbox is None:
                raise ValueError("CNI mapping still present")
            if (
                key in found
                or value(row, "-d") != public + "/32"
                or value(row, "--to-destination") != f"{pod}:{bindings[key]}"
            ):
                raise ValueError("ambiguous address or destination")
            for chain in ("PREROUTING", "OUTPUT"):
                if [
                    "-A",
                    chain,
                    "-m",
                    "addrtype",
                    "--dst-type",
                    "LOCAL",
                    "-j",
                    "CNI-HOSTPORT-DNAT",
                ] not in rows:
                    raise ValueError("missing hook")
            matching = [
                r
                for r in rows
                if r[1] == "CNI-HOSTPORT-DNAT"
                and value(r, "-j") == row[1]
                and value(r, "-p") == key[0]
                and str(key[1]) in value(r, "--dports").split(",")
            ]
            if (
                len(matching) != 1
                or value(matching[0], "--comment")
                != f'dnat name: "cbr0" id: "{sandbox}"'
            ):
                raise ValueError("unverified sandbox chain")
            found[key] = True
    if sandbox is not None and set(found) != set(bindings):
        raise ValueError("missing public bindings")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["released", "claimed", "claim-id"])
    args = parser.parse_args()

    def run(*cmd):
        return subprocess.check_output(cmd, text=True, timeout=10)

    sandbox = pod = None
    if args.mode in {"claimed", "claim-id"}:
        items = json.loads(run("k3s", "crictl", "pods", "-o", "json"))["items"]
        candidates = [
            i
            for i in items
            if i["state"] == "SANDBOX_READY"
            and i["metadata"]["namespace"] == "traefik-moscow"
            and i["labels"].get("app.kubernetes.io/name") == "traefik-moscow"
        ]
        if len(candidates) != 1:
            raise ValueError("expected one ready Moscow front sandbox")
        sandbox = candidates[0]["id"]
        status = json.loads(run("k3s", "crictl", "inspectp", sandbox))["status"]
        pod = status["network"]["ip"]
    tables = [
        run(cmd, "-t", "nat") for cmd in ("iptables-save", "iptables-legacy-save")
    ]
    verify(tables, sandbox, pod)
    if args.mode == "claim-id":
        print(sandbox)
        return
    print("CNI portmap:", args.mode, "(socket, conntrack and wire checks separate)")


if __name__ == "__main__":
    main()
