"""Read-only Linux/CRI evidence for a direct Moscow listener; never starts an owner."""

import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys

IMAGE = "docker.io/rancher/mirrored-library-traefik@sha256:aa942a00bce033c909bf1f7e861d93761be4b31a035f10d2410d33e38a8f41cf"
MESH = "10.250.0.40"
PUBLIC = "91.189.82.238"


def expected(scope):
    if scope not in ("mesh", "public"):
        raise ValueError("unknown socket scope")
    ip, tcp, udp = (
        (MESH, [49580, 49543, 49553, 49583, 49584], [49543, 49585, 49586])
        if scope == "mesh"
        else (PUBLIC, [80, 443, 32053, 32083, 32084], [443, 32085, 32086])
    )
    return {
        (proto, ip, p) for proto, ports in [("tcp", tcp), ("udp", udp)] for p in ports
    } | {("tcp", "127.0.0.1", 49544)}


def decode_address(value):
    packed = b"".join(
        int(value[i : i + 8], 16).to_bytes(4, sys.byteorder)
        for i in range(0, len(value), 8)
    )
    a = ipaddress.ip_address(packed)
    return str(getattr(a, "ipv4_mapped", None) or a)


def listeners(tables):
    if set(tables) != {"tcp", "tcp6", "udp", "udp6"}:
        raise ValueError("incomplete socket tables")
    for table, rows in tables.items():
        proto = table[:3]
        lines = rows.splitlines()
        if not lines or "local_address" not in lines[0]:
            raise ValueError("invalid socket table")
        for row in lines[1:]:
            c = row.split()
            local, port = c[1].split(":")
            remote, rport = c[2].split(":")
            if (
                c[3] != ("0A" if proto == "tcp" else "07")
                or int(remote, 16)
                or int(rport, 16)
            ):
                continue
            yield proto, decode_address(local), int(port, 16), int(c[9])


def verify(scope, rows, owned):
    want = expected(scope)
    seen = set()
    for proto, ip, port, inode in rows:
        key = (proto, ip, port)
        if inode in owned:
            if key not in want or key in seen:
                raise ValueError("unexpected or duplicate owned listener")
            seen.add(key)
        elif key in want or (
            ip in ("::", "0.0.0.0")
            and any(p == proto and n == port for p, _, n in want)
        ):
            raise ValueError("competing socket")
    if seen != want:
        raise ValueError("incomplete socket ownership")


def cri(*args):
    return json.loads(
        subprocess.check_output(["k3s", "crictl", *args], text=True, timeout=8)
    )


def identity(uid):
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", uid):
        raise ValueError("invalid Kubernetes UID")
    ids = [
        c["id"]
        for c in cri("ps", "-o", "json")["containers"]
        if c["labels"].get("io.kubernetes.pod.uid") == uid
        and c["labels"].get("io.kubernetes.pod.namespace") == "traefik-moscow"
        and c["metadata"]["name"] == "direct"
    ]
    if len(ids) != 1:
        raise ValueError("expected one direct controller")
    o = cri("inspect", ids[0])
    s = o["status"]
    pid = int(o["info"]["pid"])
    proc = Path("/proc") / str(pid)
    if (
        s["id"] != ids[0]
        or s["state"] != "CONTAINER_RUNNING"
        or s["imageRef"] != IMAGE
        or s["labels"].get("io.kubernetes.pod.uid") != uid
        or not os.path.samefile(proc / "ns/net", "/proc/1/ns/net")
        or Path(os.readlink(proc / "exe")).name != "traefik"
    ):
        raise ValueError("unexpected process, image or namespace")
    return ids[0], proc, (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]


def verify_privileges(text):
    fields = dict(line.split(":", 1) for line in text.splitlines() if ":" in line)
    if (
        any(fields[k].split() != ["65532"] * 4 for k in ("Uid", "Gid"))
        or fields["Groups"].split()
        or fields["NoNewPrivs"].strip() != "1"
        or any(
            int(fields[k], 16) != 0 for k in ("CapEff", "CapPrm", "CapInh", "CapAmb")
        )
    ):
        raise ValueError("unexpected direct controller privileges")


def inspect(scope, uid):
    before = identity(uid)
    _, proc, _ = before
    for _ in range(2):
        if scope == "public":
            verify_privileges((proc / "status").read_text())
        owned = set()
        for fd in (proc / "fd").iterdir():
            try:
                t = os.readlink(fd)
            except FileNotFoundError:
                continue
            m = re.fullmatch(r"socket:\[(\d+)\]", t)
            if m:
                owned.add(int(m[1]))
        verify(
            scope,
            listeners(
                {
                    t: (proc / "net" / t).read_text()
                    for t in ("tcp", "tcp6", "udp", "udp6")
                }
            ),
            owned,
        )
    if identity(uid) != before:
        raise ValueError("owner changed during observation")


def claim_id(scope):
    def lookup():
        rows = [
            r
            for r in cri("pods", "-o", "json")["items"]
            if r["state"] == "SANDBOX_READY"
            and r["metadata"]["namespace"] == "traefik-moscow"
            and r["labels"].get("app.kubernetes.io/name") == "moscow-direct-owner"
        ]
        if len(rows) != 1:
            raise ValueError("expected one direct-owner sandbox")
        r = rows[0]
        m = r["metadata"]
        sid = r["id"]
        uid = m["uid"]
        if not re.fullmatch(
            r"moscow-direct-owner-[a-z0-9]+-[a-z0-9]+", m["name"]
        ) or not re.fullmatch(r"[0-9a-f]{64}", sid):
            raise ValueError("invalid direct-owner identity")
        containers = cri("ps", "--pod", sid, "-o", "json")["containers"]
        if (
            len(containers) != 1
            or containers[0]["podSandboxId"] != sid
            or containers[0]["metadata"]["name"] != "direct"
            or containers[0]["labels"].get("io.kubernetes.pod.uid") != uid
        ):
            raise ValueError("ambiguous sandbox membership")
        return sid, uid, containers[0]["id"]

    first = lookup()
    inspect(scope, first[1])
    if identity(first[1])[0] != first[2] or lookup() != first:
        raise ValueError("direct sandbox changed")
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
