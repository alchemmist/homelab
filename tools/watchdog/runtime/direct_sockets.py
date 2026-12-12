#!/usr/bin/env python3
"""Read-only Linux/CRI evidence for a direct Moscow listener; never starts an owner."""

import argparse
import datetime
import hashlib
import ipaddress
import json
import os
import re
import stat
import subprocess
import sys
from collections.abc import Container, Iterable, Iterator, Mapping
from pathlib import Path
from typing import cast


def _fields(value: object) -> "dict[str, object]":
    """Return a CRI JSON value as a field mapping for read-only access."""
    return cast("dict[str, object]", value)


IMAGE = (
    "docker.io/rancher/mirrored-library-traefik"
    "@sha256:aa942a00bce033c909bf1f7e861d93761be4b31a035f10d2410d33e38a8f41cf"
)
NL_WRITER_IMAGE = (
    "ghcr.io/mhsanaei/3x-ui@sha256:1628adbd9bed680d25d6f714bef4a20f132105f4612ea294952f6665dad32e5b"
)
MESH = "10.250.0.40"
PUBLIC = "91.189.82.238"


def expected(scope: str) -> set[tuple[str, str, int]]:
    """Return the exact reviewed socket cohort for the given scope."""
    if scope not in ("mesh", "public"):
        msg = "unknown socket scope"
        raise ValueError(msg)
    ip, tcp, udp = (
        (MESH, [49580, 49543, 49553, 49583, 49584], [49543, 49585, 49586])
        if scope == "mesh"
        else (PUBLIC, [80, 443, 32053, 32083, 32084], [443, 32085, 32086])
    )
    return {(proto, ip, p) for proto, ports in [("tcp", tcp), ("udp", udp)] for p in ports} | {
        ("tcp", "127.0.0.1", 49544)
    }


def decode_address(value: str) -> str:
    """Decode a /proc network hex address into printable IPv4 form."""
    packed = b"".join(
        int(value[i : i + 8], 16).to_bytes(4, sys.byteorder) for i in range(0, len(value), 8)
    )
    a = ipaddress.ip_address(packed)
    return str(getattr(a, "ipv4_mapped", None) or a)


def listeners(tables: Mapping[str, str]) -> Iterator[tuple[str, str, int, int]]:
    """Yield parsed listening sockets from the given /proc tables."""
    if set(tables) != {"tcp", "tcp6", "udp", "udp6"}:
        msg = "incomplete socket tables"
        raise ValueError(msg)
    for table, rows in tables.items():
        proto = table[:3]
        lines = rows.splitlines()
        if not lines or "local_address" not in lines[0]:
            msg = "invalid socket table"
            raise ValueError(msg)
        for row in lines[1:]:
            c = row.split()
            local, port = c[1].split(":")
            remote, rport = c[2].split(":")
            if c[3] != ("0A" if proto == "tcp" else "07") or int(remote, 16) or int(rport, 16):
                continue
            yield proto, decode_address(local), int(port, 16), int(c[9])


def verify(scope: str, rows: Iterable[tuple[str, str, int, int]], owned: Container[int]) -> None:
    """Fail unless the owned sockets equal the reviewed cohort exactly."""
    want = expected(scope)
    seen = set()
    for proto, ip, port, inode in rows:
        key = (proto, ip, port)
        if inode in owned:
            if key not in want or key in seen:
                msg = "unexpected or duplicate owned listener"
                raise ValueError(msg)
            seen.add(key)
        elif key in want or (
            ip in ("::", "0.0.0.0") and any(p == proto and n == port for p, _, n in want)
        ):
            msg = "competing socket"
            raise ValueError(msg)
    if seen != want:
        msg = "incomplete socket ownership"
        raise ValueError(msg)


def cri(*args: str) -> "dict[str, object]":
    """Run one k3s crictl query and return its decoded JSON."""
    return cast(
        "dict[str, object]",
        json.loads(subprocess.check_output(["k3s", "crictl", *args], text=True, timeout=8)),
    )


def identity(uid: str) -> "tuple[str, Path, str]":
    """Return the reviewed direct container id, its /proc path and start time."""
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", uid):
        msg = "invalid Kubernetes UID"
        raise ValueError(msg)
    ids = [
        cast("str", row["id"])
        for row in cast("list[dict[str, object]]", cri("ps", "-o", "json")["containers"])
        if _fields(row["labels"]).get("io.kubernetes.pod.uid") == uid
        and _fields(row["labels"]).get("io.kubernetes.pod.namespace") == "traefik-moscow"
        and _fields(row["metadata"])["name"] == "direct"
    ]
    if len(ids) != 1:
        msg = "expected one direct controller"
        raise ValueError(msg)
    o = cri("inspect", ids[0])
    s = _fields(o["status"])
    pid = int(cast("str | int", _fields(o["info"])["pid"]))
    proc = Path("/proc") / str(pid)
    if (
        s["id"] != ids[0]
        or s["state"] != "CONTAINER_RUNNING"
        or s["imageRef"] != IMAGE
        or _fields(s["labels"]).get("io.kubernetes.pod.uid") != uid
        or not (proc / "ns/net").samefile("/proc/1/ns/net")
        or (proc / "exe").readlink().name != "traefik"
    ):
        msg = "unexpected process, image or namespace"
        raise ValueError(msg)
    return ids[0], proc, (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]


def verify_privileges(text: str) -> None:
    """Fail unless the controller status text shows the reviewed privilege set."""
    fields = dict(line.split(":", 1) for line in text.splitlines() if ":" in line)
    if (
        any(fields[k].split() != ["65532"] * 4 for k in ("Uid", "Gid"))
        or fields["Groups"].split()
        or fields["NoNewPrivs"].strip() != "1"
        or any(int(fields[k], 16) != 0 for k in ("CapEff", "CapPrm", "CapInh", "CapAmb"))
    ):
        msg = "unexpected direct controller privileges"
        raise ValueError(msg)


def inspect(scope: str, uid: str) -> None:
    """Re-read the owner twice, failing on any observable drift."""
    before = identity(uid)
    _, proc, _ = before
    for _ in range(2):
        if scope == "public":
            verify_privileges((proc / "status").read_text())
        owned = set()
        for fd in (proc / "fd").iterdir():
            try:
                t = fd.readlink()
            except FileNotFoundError:
                continue
            m = re.fullmatch(r"socket:\[(\d+)\]", os.fspath(t))
            if m:
                owned.add(int(m[1]))
        verify(
            scope,
            listeners({t: (proc / "net" / t).read_text() for t in ("tcp", "tcp6", "udp", "udp6")}),
            owned,
        )
    if identity(uid) != before:
        msg = "owner changed during observation"
        raise ValueError(msg)


def lookup() -> "tuple[str, str, str]":
    """Return the single reviewed direct-owner sandbox as (sid, uid, cid)."""
    rows = [
        row
        for row in cast("list[dict[str, object]]", cri("pods", "-o", "json")["items"])
        if row["state"] == "SANDBOX_READY"
        and _fields(row["metadata"])["namespace"] == "traefik-moscow"
        and _fields(row["labels"]).get("app.kubernetes.io/name") == "moscow-direct-owner"
    ]
    if len(rows) != 1:
        msg = "expected one direct-owner sandbox"
        raise ValueError(msg)
    r = rows[0]
    m = _fields(r["metadata"])
    sid = cast("str", r["id"])
    uid = cast("str", m["uid"])
    long_name = cast("str", m["name"])
    if not re.fullmatch(r"moscow-direct-owner-[a-z0-9]+-[a-z0-9]+", long_name) or not re.fullmatch(
        r"[0-9a-f]{64}", sid
    ):
        msg = "invalid direct-owner identity"
        raise ValueError(msg)
    containers = cast(
        "list[dict[str, object]]", cri("ps", "--pod", sid, "-o", "json")["containers"]
    )
    if (
        len(containers) != 1
        or containers[0]["podSandboxId"] != sid
        or _fields(containers[0]["metadata"])["name"] != "direct"
        or _fields(containers[0]["labels"]).get("io.kubernetes.pod.uid") != uid
    ):
        msg = "ambiguous sandbox membership"
        raise ValueError(msg)
    return sid, uid, cast("str", containers[0]["id"])


def claim_id(scope: str) -> str:
    """Return the sandbox id after a full membership consistency re-read."""
    first = lookup()
    inspect(scope, first[1])
    if identity(first[1])[0] != first[2] or lookup() != first:
        msg = "direct sandbox changed"
        raise ValueError(msg)
    return first[0]


def require_serving_lock(proc: Path, policy: "dict[str, object]") -> None:
    """Fail unless the direct process owns the commissioned serving interlock."""
    host = Path("/var/lib/homelab-vpn-transit/port-owner/serving.lock")
    info = host.lstat()
    if (
        info.st_mode != stat.S_IFREG | 0o444
        or info.st_uid != 0
        or info.st_nlink != 1
        or (info.st_dev, info.st_ino) != (policy["owner_device"], policy["owner_inode"])
        or not os.path.samestat(info, (proc / "root/run/vpn-owner/serving.lock").lstat())
        or not parent_owns_barrier(
            Path("/proc/locks").read_text().splitlines(),
            int(proc.name),
            info.st_dev,
            info.st_ino,
        )
    ):
        msg = "Direct process does not own the commissioned lifetime interlock"
        raise ValueError(msg)


def live_receipt(policy: "dict[str, object] | None" = None) -> "dict[str, object]":
    """Positive same-boot evidence, not an instruction to stop the sandbox."""
    first = lookup()
    cid, proc, start = identity(first[1])
    if policy is not None:
        require_serving_lock(proc, policy)
    inspect("public", first[1])
    if policy is not None:
        require_serving_lock(proc, policy)
    if cid != first[2] or lookup() != first or identity(first[1]) != (cid, proc, start):
        msg = "unstable direct owner"
        raise ValueError(msg)
    return {
        "boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "sid": first[0],
        "uid": first[1],
        "cid": cid,
        "pid": int(proc.name),
        "start": start,
    }


def cri_time_ns(value: object) -> int:
    """Parse a crictl timestamp into epoch nanoseconds.

    Crictl emits UTC RFC3339Nano, while some CRI projections use
    integer ns.
    """
    if type(value) is int or (type(value) is str and re.fullmatch(r"[0-9]{1,19}", value)):
        return int(value)
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?Z", str(value))
    if not match:
        msg = "unsupported CRI time"
        raise ValueError(msg)
    second = datetime.datetime.strptime(match[1], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.UTC)
    return int(second.timestamp()) * 1_000_000_000 + int((match[2] or "").ljust(9, "0"))


def verify_exit(receipt: "dict[str, object]") -> None:
    """Prove death of the specific formerly serving process, never of its replacements."""
    _verify_container_exit(receipt, IMAGE, "direct", "traefik-moscow")


def verify_nl_writer_exit(receipt: "dict[str, object]") -> None:
    """Necessary evidence only: neither replacement exclusion nor a native grant."""
    _verify_container_exit(receipt, NL_WRITER_IMAGE, "primary", "x-ui")


def _verify_container_exit(
    receipt: "dict[str, object]", image: str, name: str, namespace: str
) -> None:
    cid = cast("str", receipt["cid"])
    pid = cast("int", receipt["pid"])
    if (
        receipt["boot"] != Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        or not all(re.fullmatch(r"[a-f0-9]{64}", cast("str", receipt[k])) for k in ("cid", "sid"))
        or type(pid) is not int
        or pid <= 1
        or not re.fullmatch(r"[0-9]+", cast("str", receipt["start"]))
    ):
        msg = "invalid or cross-boot direct receipt"
        raise ValueError(msg)

    def terminal() -> object:
        rows = [
            row
            for row in cast(
                "list[dict[str, object]]",
                cri("ps", "-a", "--pod", cast("str", receipt["sid"]), "-o", "json")["containers"],
            )
            if row["id"] == cid
        ]
        if len(rows) != 1 or rows[0]["podSandboxId"] != receipt["sid"]:
            msg = "old container/sandbox association unavailable"
            raise ValueError(msg)
        status = _fields(cri("inspect", cid)["status"])
        labels = _fields(status["labels"])
        if (
            status["id"] != cid
            or status["state"] != "CONTAINER_EXITED"
            or status["imageRef"] != image
            or _fields(status["metadata"])["name"] != name
            or labels.get("io.kubernetes.pod.uid") != receipt["uid"]
            or labels.get("io.kubernetes.pod.namespace") != namespace
            or not 0 < cri_time_ns(status["startedAt"]) <= cri_time_ns(status["finishedAt"])
        ):
            msg = "no matching terminal CRI receipt"
            raise ValueError(msg)
        return status["finishedAt"]

    end = terminal()
    for proc in Path("/proc").iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            if cid in (proc / "cgroup").read_text() or (
                int(proc.name) == pid
                and (proc / "stat").read_text().rsplit(")", 1)[1].split()[19] == receipt["start"]
            ):
                msg = "previous process or cgroup survives"
                raise ValueError(msg)
        except FileNotFoundError:
            if proc.exists():
                raise
    if terminal() != end:
        msg = "terminal evidence changed"
        raise ValueError(msg)


PROC_LOCKS_FIELD_COUNT = 8


def parent_owns_barrier(lines: "Iterable[str]", pid: int, dev: int, ino: int) -> bool:
    """Report whether the parent holds the exported write barrier.

    A blocked request or a lock in another process is not our
    transaction.
    """
    for row in lines:
        fields = row.split()
        if (
            len(fields) != PROC_LOCKS_FIELD_COUNT
            or fields[1:5] != ["FLOCK", "ADVISORY", "WRITE", str(pid)]
            or fields[6:] != ["0", "EOF"]
        ):
            continue
        major, minor, inode = fields[5].split(":")
        if (int(major, 16), int(minor, 16), int(inode)) == (
            os.major(dev),
            os.minor(dev),
            ino,
        ):
            return True
    return False


def waiting_receipt(
    previous: "dict[str, object]", policy: "dict[str, object]"
) -> "dict[str, object]":
    """Under the host admission barrier, pin the exact waiting exec successor."""
    verify_exit(previous)
    directory = Path("/var/lib/homelab-vpn-transit/port-owner")
    gate = Path("/usr/local/libexec/vpn-direct-gate")
    lock = directory / "admission.lock"

    def snapshot() -> "dict[str, object]":
        sid, uid, cid = lookup()
        if (
            (sid, uid) != (previous["sid"], previous["uid"])
            or cid == previous["cid"]
            or not re.fullmatch(r"[a-f0-9]{64}", cid)
        ):
            msg = "not an exact same-sandbox replacement"
            raise ValueError(msg)
        row = cri("inspect", cid)
        status = _fields(row["status"])
        pid = int(cast("str | int", _fields(row["info"])["pid"]))
        if (
            pid <= 1
            or status["id"] != cid
            or status["state"] != "CONTAINER_RUNNING"
            or status["imageRef"] != IMAGE
            or _fields(status["metadata"])["name"] != "direct"
            or _fields(status["labels"]).get("io.kubernetes.pod.namespace") != "traefik-moscow"
            or _fields(status["labels"]).get("io.kubernetes.pod.uid") != uid
        ):
            msg = "replacement runtime identity mismatch"
            raise ValueError(msg)
        proc = Path("/proc", str(pid))
        owner = proc / "root/run/vpn-owner"
        exe = proc / "exe"
        st = lock.lstat()
        gs = gate.lstat()
        if (
            not parent_owns_barrier(
                Path("/proc/locks").read_text().splitlines(),
                os.getppid(),
                st.st_dev,
                st.st_ino,
            )
            or not owner.samefile(directory)
            or not (owner / "admission.lock").samefile(lock)
            or not (proc / "ns/net").samefile("/proc/1/ns/net")
            or not exe.samefile(gate)
            or not (proc / "root/run/vpn-direct-gate").samefile(gate)
            or st.st_mode != stat.S_IFREG | 0o444
            or st.st_uid
            or st.st_nlink != 1
            or (st.st_dev, st.st_ino) != (policy["device"], policy["inode"])
            or gs.st_mode != stat.S_IFREG | 0o755
            or gs.st_uid
            or gs.st_nlink != 1
            or hashlib.sha256(exe.read_bytes()).hexdigest() != policy["sha256"]
            or any(os.path.lexists(owner / name) for name in ("direct", "cluster"))
        ):
            msg = "replacement is not behind the commissioned gate"
            raise ValueError(msg)
        return {
            "boot": previous["boot"],
            "sid": sid,
            "uid": uid,
            "cid": cid,
            "pid": pid,
            "start": (proc / "stat").read_text().rsplit(")", 1)[1].split()[19],
        }

    first = snapshot()
    if snapshot() != first:
        msg = "waiting replacement changed"
        raise ValueError(msg)
    return first


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("scope", choices=["mesh", "public"])
    p.add_argument("uid")
    a = p.parse_args()
    if a.scope == "public" and a.uid == "locked-live-receipt":
        print(json.dumps(live_receipt(json.load(sys.stdin))))
        raise SystemExit(0)
    if a.scope == "public" and a.uid == "live-receipt":
        print(json.dumps(live_receipt()))
        raise SystemExit(0)
    if a.scope == "public" and a.uid == "waiting-receipt":
        evidence = json.load(sys.stdin)
        print(json.dumps(waiting_receipt(evidence["previous"], evidence["policy"])))
        raise SystemExit(0)
    if a.scope == "public" and a.uid == "exit-receipt":
        detail = json.load(sys.stdin)
        verify_exit(detail)
        print("exact previous direct process exited")
        raise SystemExit(0)
    if a.uid == "claim-id":
        print(claim_id(a.scope))
        raise SystemExit(0)
    inspect(a.scope, a.uid)
    print(
        "exact direct socket owner verified; CNI, authenticated wire and fencing evidence separate"
    )
