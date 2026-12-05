"""Read-only Linux/CRI evidence for a direct Moscow listener; never starts an owner."""

import argparse
import ipaddress
import json
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import NoReturn

IMAGE = (
    "docker.io/rancher/mirrored-library-traefik@sha256:"
    "aa942a00bce033c909bf1f7e861d93761be4b31a035f10d2410d33e38a8f41cf"
)
MESH = "10.250.0.40"
PUBLIC = "91.189.82.238"
LISTEN_STATE = {"tcp": "0A", "udp": "07"}


def reject(reason: str) -> NoReturn:
    """Abort the read-only inspection with one reviewed failure code."""
    raise ValueError(reason)


def expected(scope: str) -> set[tuple[str, str, int]]:
    """Return the exact mesh/public listener set expected from the direct owner."""
    if scope not in ("mesh", "public"):
        reject("unknown socket scope")
    ip, tcp, udp = (
        (MESH, [49580, 49543, 49553, 49583, 49584], [49543, 49585, 49586])
        if scope == "mesh"
        else (PUBLIC, [80, 443, 32053, 32083, 32084], [443, 32085, 32086])
    )
    return {(proto, ip, p) for proto, ports in [("tcp", tcp), ("udp", udp)] for p in ports} | {
        ("tcp", "127.0.0.1", 49544)
    }


def decode_address(value: str) -> str:
    """Decode an ss hex local address into its canonical textual form."""
    packed = b"".join(
        int(value[i : i + 8], 16).to_bytes(4, sys.byteorder) for i in range(0, len(value), 8)
    )
    a = ipaddress.ip_address(packed)
    return str(getattr(a, "ipv4_mapped", None) or a)


def listeners(tables: dict[str, str]) -> Iterator[tuple[str, str, int, int]]:
    """Yield the listening (proto, address, port, inode) rows of the socket tables."""
    if set(tables) != {"tcp", "tcp6", "udp", "udp6"}:
        reject("incomplete socket tables")
    for table, rows in tables.items():
        proto = table[:3]
        lines = rows.splitlines()
        if not lines or "local_address" not in lines[0]:
            reject("invalid socket table")
        for row in lines[1:]:
            c = row.split()
            local, port = c[1].split(":")
            remote, rport = c[2].split(":")
            if c[3] != LISTEN_STATE[proto] or int(remote, 16) or int(rport, 16):
                continue
            yield proto, decode_address(local), int(port, 16), int(c[9])


def verify(scope: str, rows: Iterable[tuple[str, str, int, int]], owned: set[int]) -> None:
    """Reject competing or incomplete direct socket ownership evidence."""
    want = expected(scope)
    seen = set()
    wildcard_ipv4 = str(ipaddress.IPv4Address(0))
    for proto, ip, port, inode in rows:
        key = (proto, ip, port)
        if inode in owned:
            if key not in want or key in seen:
                reject("unexpected or duplicate owned listener")
            seen.add(key)
        elif key in want or (
            ip in ("::", wildcard_ipv4) and any(p == proto and n == port for p, _, n in want)
        ):
            reject("competing socket")
    if seen != want:
        reject("incomplete socket ownership")


def view(target: object) -> dict[str, object]:
    """Narrow an untrusted CRI JSON object or refuse the snapshot."""
    if not isinstance(target, dict):
        reject("expected a JSON object")
    return target


def entries(target: object) -> list[object]:
    """Narrow an untrusted CRI JSON array or refuse the snapshot."""
    if not isinstance(target, list):
        reject("expected a JSON array")
    return target


def cri(*args: str) -> object:
    """Return the raw crictl JSON for the reviewed query."""
    return json.loads(subprocess.check_output(["k3s", "crictl", *args], text=True, timeout=8))


def identity(uid: str) -> tuple[str, Path, str]:
    """Resolve the single direct controller container to its proc handle."""
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", uid):
        reject("invalid Kubernetes UID")
    containers = entries(view(cri("ps", "-o", "json"))["containers"])
    ids: list[str] = []
    for raw in containers:
        c = view(raw)
        labels = view(c["labels"])
        meta = view(c["metadata"])
        if (
            labels.get("io.kubernetes.pod.uid") == uid
            and labels.get("io.kubernetes.pod.namespace") == "traefik-moscow"
            and meta["name"] == "direct"
        ):
            cid = c["id"]
            if not isinstance(cid, str):
                reject("container id must be a string")
            ids.append(cid)
    if len(ids) != 1:
        reject("expected one direct controller")
    owner = view(cri("inspect", ids[0]))
    s = view(owner["status"])
    slabels = view(s["labels"])
    pid_raw = view(owner["info"])["pid"]
    if not isinstance(pid_raw, (int, str)):
        reject("container pid must be numeric")
    pid = int(pid_raw)
    proc = Path("/proc") / str(pid)
    if (
        s["id"] != ids[0]
        or s["state"] != "CONTAINER_RUNNING"
        or s["imageRef"] != IMAGE
        or slabels.get("io.kubernetes.pod.uid") != uid
        or not (proc / "ns/net").samefile("/proc/1/ns/net")
        or (proc / "exe").readlink().name != "traefik"
    ):
        reject("unexpected process, image or namespace")
    return ids[0], proc, (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]


def verify_privileges(text: str) -> None:
    """Reject any privilege relief beyond the reviewed non-root direct owner."""
    fields = dict(line.split(":", 1) for line in text.splitlines() if ":" in line)
    if (
        any(fields[k].split() != ["65532"] * 4 for k in ("Uid", "Gid"))
        or fields["Groups"].split()
        or fields["NoNewPrivs"].strip() != "1"
        or any(int(fields[k], 16) != 0 for k in ("CapEff", "CapPrm", "CapInh", "CapAmb"))
    ):
        reject("unexpected direct controller privileges")


def inspect(scope: str, uid: str) -> None:
    """Re-verify identity and exact socket ownership across two observations."""
    before = identity(uid)
    _, proc, _ = before
    for _ in range(2):
        if scope == "public":
            verify_privileges((proc / "status").read_text())
        owned = set()
        for fd in (proc / "fd").iterdir():
            try:
                t = str(fd.readlink())
            except FileNotFoundError:
                continue
            m = re.fullmatch(r"socket:\[(\d+)\]", t)
            if m:
                owned.add(int(m[1]))
        net_tables = {t: (proc / "net" / t).read_text() for t in ("tcp", "tcp6", "udp", "udp6")}
        verify(scope, listeners(net_tables), owned)
    if identity(uid) != before:
        reject("owner changed during observation")


def lookup_owner() -> tuple[str, str, str]:
    """Return the single reviewed (sandbox id, pod uid, container id)."""
    rows: list[dict[str, object]] = []
    items = entries(view(cri("pods", "-o", "json"))["items"])
    for raw in items:
        r = view(raw)
        labels = view(r["labels"])
        if (
            r["state"] == "SANDBOX_READY"
            and view(r["metadata"])["namespace"] == "traefik-moscow"
            and labels.get("app.kubernetes.io/name") == "moscow-direct-owner"
        ):
            rows.append(r)
    if len(rows) != 1:
        reject("expected one direct-owner sandbox")
    r = rows[0]
    m = view(r["metadata"])
    sid = r["id"]
    uid = m["uid"]
    if not isinstance(sid, str) or not isinstance(uid, str):
        reject("direct-owner identity must be strings")
    if not re.fullmatch(
        r"moscow-direct-owner-[a-z0-9]+-[a-z0-9]+", str(m["name"])
    ) or not re.fullmatch(r"[0-9a-f]{64}", sid):
        reject("invalid direct-owner identity")
    containers = entries(view(cri("ps", "--pod", sid, "-o", "json"))["containers"])
    if len(containers) != 1:
        reject("ambiguous sandbox membership")
    c = view(containers[0])
    clabels = view(c["labels"])
    cid = c["id"]
    if not isinstance(cid, str):
        reject("container id must be a string")
    if (
        c["podSandboxId"] != sid
        or view(c["metadata"])["name"] != "direct"
        or clabels.get("io.kubernetes.pod.uid") != uid
    ):
        reject("ambiguous sandbox membership")
    return sid, uid, cid


def claim_id(scope: str) -> str:
    """Return the reviewed sandbox id after a stable two-observation claim."""
    first = lookup_owner()
    inspect(scope, first[1])
    if identity(first[1])[0] != first[2] or lookup_owner() != first:
        reject("direct sandbox changed")
    return first[0]


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("scope", choices=["mesh", "public"])
    p.add_argument("uid")
    a = p.parse_args()
    if a.uid == "claim-id":
        print(claim_id(a.scope))
        raise SystemExit(0)
    inspect(a.scope, a.uid)
    print(
        "exact direct socket owner verified; CNI, authenticated wire and fencing evidence separate"
    )
