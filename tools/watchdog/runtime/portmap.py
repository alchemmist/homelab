"""Read-only evidence for Moscow CNI portmap; socket binds are a separate gate."""

import argparse
import ipaddress
import json
import re
import shlex
import subprocess
from typing import NoReturn

PUBLIC = "91.189.82.238"
BINDINGS = {
    ("tcp", 80): 8080,
    ("tcp", 443): 10443,
    ("udp", 443): 8443,
    **{("tcp", p): p for p in (32053, 32083, 32084)},
    **{("udp", p): p for p in (32085, 32086)},
}


def value(row: list[str], key: str) -> str:
    """Return the single argument that follows the key in the iptables row."""
    if row.count(key) != 1:
        reason = f"expected one {key}"
        raise ValueError(reason)
    return row[row.index(key) + 1]


def reject(reason: str) -> NoReturn:
    """Abort the read-only inspection with one reviewed failure code."""
    raise ValueError(reason)


def entries(target: object) -> list[object]:
    """Narrow an untrusted JSON array or refuse the snapshot."""
    if not isinstance(target, list):
        reject("expected a JSON array")
    return target


def view(target: object) -> dict[str, object]:
    """Narrow an untrusted JSON object or refuse the snapshot."""
    if not isinstance(target, dict):
        reject("expected a JSON object")
    return target


def require_hooks(rows: list[list[str]]) -> None:
    """Require both local hooks wired into the hostport DNAT chain."""
    for chain in ("PREROUTING", "OUTPUT"):
        hook = [
            "-A",
            chain,
            "-m",
            "addrtype",
            "--dst-type",
            "LOCAL",
            "-j",
            "CNI-HOSTPORT-DNAT",
        ]
        if hook not in rows:
            reject("missing hook")


def hostport_rows(table: str) -> list[list[str]]:
    """Parse the nat snapshot rows of one backend."""
    raw = table.splitlines()
    if raw and ("*nat" not in raw or "COMMIT" not in raw):
        reject("incomplete nat snapshot")
    return [shlex.split(line) for line in raw if line.startswith("-A ")]


def require_owner_shape(sandbox: str | None, pod: str | None) -> None:
    """Validate the reviewed owner references together."""
    if sandbox is not None and not re.fullmatch("[a-f0-9]{64}", sandbox):
        reject("bad sandbox")
    if (pod is None) != (sandbox is None):
        reject("incomplete owner")
    if pod is not None:
        ipaddress.IPv4Address(pod)


def require_single_chain(
    rows: list[list[str]], row: list[str], key: tuple[str, int], sandbox: str
) -> None:
    """Require exactly one hostport chain entry carrying this pod comment."""
    matching = [
        r
        for r in rows
        if r[1] == "CNI-HOSTPORT-DNAT"
        and value(r, "-j") == row[1]
        and value(r, "-p") == key[0]
        and str(key[1]) in value(r, "--dports").split(",")
    ]
    comment = f'dnat name: "cbr0" id: "{sandbox}"'
    if len(matching) != 1 or value(matching[0], "--comment") != comment:
        reject("unverified sandbox chain")


def verify(
    tables: list[str],
    sandbox: str | None = None,
    pod: str | None = None,
    *,
    public: str = PUBLIC,
    bindings: dict[tuple[str, int], int] = BINDINGS,
) -> None:
    """Reject partial/duplicate, wildcard and orphaned mappings; inspect both backends."""
    address = ipaddress.IPv4Address(public)
    require_owner_shape(sandbox, pod)
    found = {}
    for table in tables:
        rows = hostport_rows(table)
        for row in rows:
            if not row[1].startswith("CNI-DN-") or value(row, "-j") != "DNAT":
                continue
            if "-d" in row and address not in ipaddress.ip_network(value(row, "-d"), strict=False):
                continue
            key = (value(row, "-p"), int(value(row, "--dport")))
            if key not in bindings:
                continue
            if sandbox is None:
                reject("CNI mapping still present")
            if (
                key in found
                or value(row, "-d") != public + "/32"
                or value(row, "--to-destination") != f"{pod}:{bindings[key]}"
            ):
                reject("ambiguous address or destination")
            require_hooks(rows)
            require_single_chain(rows, row, key, sandbox)
            found[key] = True
    if sandbox is not None and set(found) != set(bindings):
        reject("missing public bindings")


def main() -> None:
    """Print or verify the Moscow CNI portmap evidence."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["released", "claimed", "claim-id"])
    args = parser.parse_args()

    def run(*cmd: str) -> str:
        return subprocess.check_output(cmd, text=True, timeout=10)

    sandbox: str | None = None
    pod: str | None = None
    if args.mode in {"claimed", "claim-id"}:
        items = entries(json.loads(run("k3s", "crictl", "pods", "-o", "json"))["items"])
        candidates: list[dict[str, object]] = []
        for raw in items:
            podinfo = view(raw)
            meta = view(podinfo["metadata"])
            labels = view(podinfo["labels"])
            if (
                podinfo["state"] == "SANDBOX_READY"
                and meta["namespace"] == "traefik-moscow"
                and labels.get("app.kubernetes.io/name") == "traefik-moscow"
            ):
                candidates.append(podinfo)
        if len(candidates) != 1:
            reject("expected one ready Moscow front sandbox")
        candidate_id = candidates[0]["id"]
        if not isinstance(candidate_id, str):
            reject("sandbox id must be a string")
        sandbox = candidate_id
        status = view(view(json.loads(run("k3s", "crictl", "inspectp", sandbox)))["status"])
        pod_ip = view(status["network"])["ip"]
        if not isinstance(pod_ip, str):
            reject("pod ip must be a string")
        pod = pod_ip
    tables = [run(cmd, "-t", "nat") for cmd in ("iptables-save", "iptables-legacy-save")]
    verify(tables, sandbox, pod)
    if args.mode == "claim-id":
        if sandbox is None:
            reject("sandbox id is required for claim-id")
        print(sandbox)
        return
    print("CNI portmap:", args.mode, "(socket, conntrack and wire checks separate)")


if __name__ == "__main__":
    main()
