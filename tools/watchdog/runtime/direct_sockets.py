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
from collections.abc import Iterator
from pathlib import Path
from typing import cast

IMAGE = (
    "docker.io/rancher/mirrored-library-traefik"
    "@sha256:aa942a00bce033c909bf1f7e861d93761be4b31a035f10d2410d33e38a8f41cf"
)
MESH = "10.250.0.40"
PUBLIC = "91.189.82.238"
ANY_ADDRESS = str(ipaddress.ip_address(0))
BARRIER_FIELD_COUNT = 8
SINGLETON_IDS = 1


def field_map(value: object) -> dict[str, object]:
    """Narrow a decoded JSON object for typed access."""
    return cast("dict[str, object]", value)


def row_list(value: object) -> list[dict[str, object]]:
    """Narrow a decoded JSON array for typed access."""
    return cast("list[dict[str, object]]", value)


def expected(scope: str) -> set[tuple[str, str, int]]:
    """Return the exact commissioned listener set for the scope."""
    if scope not in ("mesh", "public"):
        failure = "unknown socket scope"
        raise ValueError(failure)
    ip, tcp, udp = (
        (MESH, [49580, 49543, 49553, 49583, 49584], [49543, 49585, 49586])
        if scope == "mesh"
        else (PUBLIC, [80, 443, 32053, 32083, 32084], [443, 32085, 32086])
    )
    return {
        (proto, ip, p) for proto, ports in [("tcp", tcp), ("udp", udp)] for p in ports
    } | {("tcp", "127.0.0.1", 49544)}


def decode_address(value: str) -> str:
    """Decode a hex procps socket address into a readable IP literal."""
    packed = b"".join(
        int(value[i : i + 8], 16).to_bytes(4, sys.byteorder)
        for i in range(0, len(value), 8)
    )
    a = ipaddress.ip_address(packed)
    return str(getattr(a, "ipv4_mapped", None) or a)


def listeners(tables: dict[str, str]) -> Iterator[tuple[str, str, int, int]]:
    """Yield the listening sockets and inodes reported by one proc set."""
    if set(tables) != {"tcp", "tcp6", "udp", "udp6"}:
        failure = "incomplete socket tables"
        raise ValueError(failure)
    for table, rows in tables.items():
        proto = table[:3]
        lines = rows.splitlines()
        if not lines or "local_address" not in lines[0]:
            failure = "invalid socket table"
            raise ValueError(failure)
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


def verify(
    scope: str, rows: Iterator[tuple[str, str, int, int]], owned: set[int]
) -> None:
    """Compare the observed listening sockets against the commissioned set."""
    want = expected(scope)
    seen = set()
    for proto, ip, port, inode in rows:
        key = (proto, ip, port)
        if inode in owned:
            if key not in want or key in seen:
                failure = "unexpected or duplicate owned listener"
                raise ValueError(failure)
            seen.add(key)
        elif key in want or (
            ip in ("::", ANY_ADDRESS)
            and any(p == proto and n == port for p, _, n in want)
        ):
            failure = "competing socket"
            raise ValueError(failure)
    if seen != want:
        failure = "incomplete socket ownership"
        raise ValueError(failure)


def cri(*args: str) -> object:
    """Run one read-only crictl query and return its decoded JSON."""
    return json.loads(
        subprocess.check_output(["k3s", "crictl", *args], text=True, timeout=8)
    )


def identity(uid: str) -> tuple[str, Path, str]:
    """Pin the one running direct container behind the given pod uid."""
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", uid):
        failure = "invalid Kubernetes UID"
        raise ValueError(failure)
    containers = row_list(field_map(cri("ps", "-o", "json"))["containers"])
    ids = [
        str(c["id"])
        for c in containers
        if field_map(c["labels"]).get("io.kubernetes.pod.uid") == uid
        and field_map(c["labels"]).get("io.kubernetes.pod.namespace")
        == "traefik-moscow"
        and str(field_map(c["metadata"])["name"]) == "direct"
    ]
    if len(ids) != SINGLETON_IDS:
        failure = "expected one direct controller"
        raise ValueError(failure)
    inspected = field_map(cri("inspect", ids[0]))
    s = field_map(inspected["status"])
    pid = int(str(field_map(inspected["info"])["pid"]))
    proc = Path("/proc") / str(pid)
    if (
        s["id"] != ids[0]
        or s["state"] != "CONTAINER_RUNNING"
        or s["imageRef"] != IMAGE
        or field_map(s["labels"]).get("io.kubernetes.pod.uid") != uid
        or (proc / "ns/net").samefile("/proc/1/ns/net")
        or (proc / "exe").readlink().name != "traefik"
    ):
        failure = "unexpected process, image or namespace"
        raise ValueError(failure)
    return ids[0], proc, (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]


def verify_privileges(text: str) -> None:
    """Reject any unexpected uid, gid, capability or no-new-privs drift."""
    fields = dict(line.split(":", 1) for line in text.splitlines() if ":" in line)
    if (
        any(fields[k].split() != ["65532"] * 4 for k in ("Uid", "Gid"))
        or fields["Groups"].split()
        or fields["NoNewPrivs"].strip() != "1"
        or any(
            int(fields[k], 16) != 0 for k in ("CapEff", "CapPrm", "CapInh", "CapAmb")
        )
    ):
        failure = "unexpected direct controller privileges"
        raise ValueError(failure)


def inspect(scope: str, uid: str) -> None:
    """Observe the owner twice without ever starting or stopping it."""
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
        failure = "owner changed during observation"
        raise ValueError(failure)


def lookup() -> tuple[str, str, str]:
    """Return the exact direct-owner sandbox id, pod uid and container id."""
    rows = [
        r
        for r in row_list(field_map(cri("pods", "-o", "json"))["items"])
        if r["state"] == "SANDBOX_READY"
        and str(field_map(r["metadata"])["namespace"]) == "traefik-moscow"
        and field_map(r["labels"]).get("app.kubernetes.io/name")
        == "moscow-direct-owner"
    ]
    if len(rows) != SINGLETON_IDS:
        failure = "expected one direct-owner sandbox"
        raise ValueError(failure)
    r = rows[0]
    m = field_map(r["metadata"])
    sid = str(r["id"])
    uid = str(m["uid"])
    if not re.fullmatch(
        r"moscow-direct-owner-[a-z0-9]+-[a-z0-9]+", str(m["name"])
    ) or not re.fullmatch(r"[0-9a-f]{64}", sid):
        failure = "invalid direct-owner identity"
        raise ValueError(failure)
    containers = row_list(
        field_map(cri("ps", "--pod", sid, "-o", "json"))["containers"]
    )
    if (
        len(containers) != SINGLETON_IDS
        or containers[0]["podSandboxId"] != sid
        or str(field_map(containers[0]["metadata"])["name"]) != "direct"
        or field_map(containers[0]["labels"]).get("io.kubernetes.pod.uid") != uid
    ):
        failure = "ambiguous sandbox membership"
        raise ValueError(failure)
    return sid, uid, str(containers[0]["id"])


def claim_id(scope: str) -> str:
    """Return the sandbox id that must never change across one inspection."""
    first = lookup()
    inspect(scope, first[1])
    if identity(first[1])[0] != first[2] or lookup() != first:
        failure = "direct sandbox changed"
        raise ValueError(failure)
    return first[0]


def require_serving_lock(proc: Path, policy: dict[str, object]) -> None:
    """Verify the commissioned lifetime interlock is held by this exact owner."""
    host = Path("/var/lib/homelab-vpn-transit/port-owner/serving.lock")
    info = host.lstat()
    if (
        info.st_mode != stat.S_IFREG | 0o444
        or info.st_uid != 0
        or info.st_nlink != 1
        or (info.st_dev, info.st_ino) != (policy["owner_device"], policy["owner_inode"])
        or not os.path.samestat(
            info, (proc / "root/run/vpn-owner/serving.lock").lstat()
        )
        or not parent_owns_barrier(
            Path("/proc/locks").read_text().splitlines(),
            int(proc.name),
            info.st_dev,
            info.st_ino,
        )
    ):
        failure = "Direct process does not own the commissioned lifetime interlock"
        raise ValueError(failure)


def live_receipt(policy: dict[str, object] | None = None) -> dict[str, object]:
    """Positive same-boot evidence, not an instruction to stop the sandbox."""
    first = lookup()
    cid, proc, start = identity(first[1])
    if policy is not None:
        require_serving_lock(proc, policy)
    inspect("public", first[1])
    if policy is not None:
        require_serving_lock(proc, policy)
    if cid != first[2] or lookup() != first or identity(first[1]) != (cid, proc, start):
        failure = "unstable direct owner"
        raise ValueError(failure)
    return {
        "boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "sid": first[0],
        "uid": first[1],
        "cid": cid,
        "pid": int(proc.name),
        "start": start,
    }


def cri_time_ns(value: object) -> int:
    """Crictl emits UTC RFC3339Nano, while some CRI projections use integer ns."""
    if type(value) is int or (
        type(value) is str and re.fullmatch(r"[0-9]{1,19}", value)
    ):
        return int(value)
    match = re.fullmatch(
        r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?Z", str(value)
    )
    if not match:
        failure = "unsupported CRI time"
        raise ValueError(failure)
    second = datetime.datetime.strptime(match[1], "%Y-%m-%dT%H:%M:%S").replace(
        tzinfo=datetime.UTC
    )
    return int(second.timestamp()) * 1_000_000_000 + int((match[2] or "").ljust(9, "0"))


def verify_exit(receipt: dict[str, object]) -> None:
    """Prove death of the specific formerly serving process, never of its replacements."""
    cid = receipt["cid"]
    if (
        receipt["boot"] != Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        or not all(
            re.fullmatch(r"[a-f0-9]{64}", str(receipt[k])) for k in ("cid", "sid")
        )
        or type(receipt["pid"]) is not int
        or receipt["pid"] <= 1
        or not re.fullmatch(r"[0-9]+", str(receipt["start"]))
    ):
        failure = "invalid or cross-boot direct receipt"
        raise ValueError(failure)

    def terminal() -> object:
        """Return the durable exit timestamp after proving the container died."""
        rows = [
            r
            for r in row_list(
                field_map(cri("ps", "-a", "--pod", str(receipt["sid"]), "-o", "json"))[
                    "containers"
                ]
            )
            if r["id"] == cid
        ]
        if len(rows) != SINGLETON_IDS or rows[0]["podSandboxId"] != str(receipt["sid"]):
            failure = "old container/sandbox association unavailable"
            raise ValueError(failure)
        status = field_map(field_map(cri("inspect", str(cid)))["status"])
        labels = field_map(status["labels"])
        if (
            status["id"] != cid
            or status["state"] != "CONTAINER_EXITED"
            or status["imageRef"] != IMAGE
            or str(field_map(status["metadata"])["name"]) != "direct"
            or labels.get("io.kubernetes.pod.uid") != receipt["uid"]
            or labels.get("io.kubernetes.pod.namespace") != "traefik-moscow"
            or not 0
            < cri_time_ns(status["startedAt"])
            <= cri_time_ns(status["finishedAt"])
        ):
            failure = "no matching terminal CRI receipt"
            raise ValueError(failure)
        return status["finishedAt"]

    end = terminal()
    scan_survivors(receipt, str(cid))
    if terminal() != end:
        failure = "terminal evidence changed"
        raise ValueError(failure)


def scan_survivors(receipt: dict[str, object], cid: str) -> None:
    """Fail if the exited container id or its original pid still appears alive."""
    for proc in Path("/proc").iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            if cid in (proc / "cgroup").read_text() or (
                int(proc.name) == receipt["pid"]
                and (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
                == receipt["start"]
            ):
                failure = "previous process or cgroup survives"
                raise ValueError(failure)
        except FileNotFoundError:
            if proc.exists():
                raise


def parent_owns_barrier(lines: list[str], pid: int, dev: int, ino: int) -> bool:
    """Check a blocked request or lock in another process is not our transaction."""
    for row in lines:
        fields = row.split()
        if (
            len(fields) != BARRIER_FIELD_COUNT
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
    previous: dict[str, object], policy: dict[str, object]
) -> dict[str, object]:
    """Under the host admission barrier, pin the exact waiting exec successor."""
    verify_exit(previous)
    directory = Path("/var/lib/homelab-vpn-transit/port-owner")
    gate = Path("/usr/local/libexec/vpn-direct-gate")
    lock = directory / "admission.lock"

    def snapshot() -> dict[str, object]:
        """Pin the exact waiting exec successor under the admission barrier."""
        sid, uid, cid = lookup()
        if (
            (sid, uid) != (previous["sid"], previous["uid"])
            or cid == previous["cid"]
            or not re.fullmatch(r"[a-f0-9]{64}", cid)
        ):
            failure = "not an exact same-sandbox replacement"
            raise ValueError(failure)
        row = field_map(cri("inspect", cid))
        status = field_map(row["status"])
        pid = int(str(field_map(row["info"])["pid"]))
        if (
            pid <= 1
            or status["id"] != cid
            or status["state"] != "CONTAINER_RUNNING"
            or status["imageRef"] != IMAGE
            or str(field_map(status["metadata"])["name"]) != "direct"
            or field_map(status["labels"]).get("io.kubernetes.pod.namespace")
            != "traefik-moscow"
            or field_map(status["labels"]).get("io.kubernetes.pod.uid") != uid
        ):
            failure = "replacement runtime identity mismatch"
            raise ValueError(failure)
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
            failure = "replacement is not behind the commissioned gate"
            raise ValueError(failure)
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
        failure = "waiting replacement changed"
        raise ValueError(failure)
    return first


def emit(payload: object) -> None:
    """Write one line of machine-readable output exactly like print would."""
    sys.stdout.write(f"{payload}\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("scope", choices=["mesh", "public"])
    p.add_argument("uid")
    a = p.parse_args()
    if a.scope == "public" and a.uid == "locked-live-receipt":
        emit(json.dumps(live_receipt(cast("dict[str, object]", json.load(sys.stdin)))))
        raise SystemExit(0)
    if a.scope == "public" and a.uid == "live-receipt":
        emit(json.dumps(live_receipt()))
        raise SystemExit(0)
    if a.scope == "public" and a.uid == "waiting-receipt":
        evidence = cast("dict[str, object]", json.load(sys.stdin))
        emit(
            json.dumps(
                waiting_receipt(
                    field_map(evidence["previous"]),
                    field_map(evidence["policy"]),
                )
            )
        )
        raise SystemExit(0)
    if a.scope == "public" and a.uid == "exit-receipt":
        detail = cast("dict[str, object]", json.load(sys.stdin))
        verify_exit(detail)
        emit("exact previous direct process exited")
        raise SystemExit(0)
    if a.uid == "claim-id":
        emit(claim_id(a.scope))
        raise SystemExit(0)
    inspect(a.scope, a.uid)
    emit(
        "exact direct socket owner verified; CNI, authenticated wire and "
        "fencing evidence separate"
    )
