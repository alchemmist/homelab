#!/usr/bin/env python3
"""Independent root-only WG/AWG payload witness; provision dedicated peers separately."""

import contextlib
import ipaddress
import os
import re
import secrets
import socket
import stat
import subprocess
import time
from pathlib import Path

ROOT = Path("/etc/homelab-vpn-tunnel-witness")
TARGET = "1.1.1.1"
DEDICATED_PEER_PREFIXLEN = 32
WG_ENDPOINT_FIELD_COUNT = 2
FRESH_HANDSHAKE_WINDOW_SECONDS = 10
UAPI_REPLY_LIMIT_BYTES = 65536


def run(*args: str) -> str:
    """Never include tool output or client material in failure reports."""
    result = subprocess.run(args, capture_output=True, timeout=4, check=False)
    if result.returncode:
        message = "Witness operation failed"
        raise RuntimeError(message)
    return result.stdout.decode().strip()


def protected(path: Path, mode: int) -> None:
    """Accept only the provisioned root-owned directory or private regular file."""
    st = path.lstat()
    if st.st_uid != 0 or st.st_mode != mode or (stat.S_ISREG(mode) and st.st_nlink != 1):
        message = "Untrusted witness provisioning"
        raise RuntimeError(message)


def peer(protocol: str) -> None:
    """Create the transport in the uplink namespace, with payload routing isolated."""
    tool, kind, port = {
        "wg": ("/usr/bin/wg", "wireguard", 32085),
        "awg": ("/usr/bin/awg", "amneziawg", 32086),
    }[protocol]
    conf, address = ROOT / (protocol + ".conf"), ROOT / (protocol + ".address")
    for path in (conf, address):
        protected(path, stat.S_IFREG | 0o600)
    addr = ipaddress.IPv4Interface(address.read_text().strip())
    if addr.network.prefixlen != DEDICATED_PEER_PREFIXLEN or str(addr.ip) == TARGET:
        message = "Expected dedicated client /32"
        raise RuntimeError(message)
    name = "vp" + secrets.token_hex(5)
    ip = "/usr/bin/ip"
    run(ip, "netns", "add", name)
    try:
        run(ip, "link", "add", name, "type", kind)
        try:
            run(ip, "link", "set", name, "netns", name)
        except BaseException:
            run(ip, "link", "del", name)
            raise
        prefix = (ip, "netns", "exec", name, tool)
        run(*prefix, "setconf", name, str(conf))
        endpoints = run(*prefix, "show", name, "endpoints").split()
        if len(endpoints) != WG_ENDPOINT_FIELD_COUNT or endpoints[1] != f"91.189.82.238:{port}":
            message = "Unexpected public VPN peer"
            raise RuntimeError(message)
        if run(*prefix, "show", name, "latest-handshakes").split() != [
            endpoints[0],
            "0",
        ]:
            message = "Expected a new peer session"
            raise RuntimeError(message)
        run(ip, "-n", name, "addr", "add", str(addr), "dev", name)
        run(ip, "-n", name, "link", "set", name, "up")
        run(ip, "-n", name, "route", "add", TARGET + "/32", "dev", name)
        run(
            ip,
            "netns",
            "exec",
            name,
            "/usr/bin/ping",
            "-n",
            "-c",
            "1",
            "-W",
            "2",
            TARGET,
        )
        key, epoch = run(*prefix, "show", name, "latest-handshakes").split()
        if (
            key != endpoints[0]
            or not 0 <= time.time() - int(epoch) < FRESH_HANDSHAKE_WINDOW_SECONDS
        ):
            message = "No fresh handshake"
            raise RuntimeError(message)
    finally:
        run(ip, "netns", "del", name)


def validated_settings(text: str) -> str:
    """Accept one dedicated peer and only the witness payload route."""
    lines = text.strip().splitlines()
    pairs = [line.partition("=") for line in lines]
    fields = {k: v for k, _, v in pairs}
    expected = {"private_key", "public_key", "endpoint", "allowed_ip"}
    optional = {
        "preshared_key",
        "jc",
        "jmin",
        "jmax",
        *(f"{letter}{n}" for letter in "shi" for n in range(1, 6)),
    }
    if (
        len(fields) != len(lines)
        or not expected <= fields.keys() <= expected | optional
        or any(not sep or not v or not v.isprintable() for _, sep, v in pairs)
        or fields["endpoint"] != "91.189.82.238:32086"
        or fields["allowed_ip"] != TARGET + "/32"
        or any(not re.fullmatch("[a-f0-9]{64}", fields[k]) for k in ("private_key", "public_key"))
        or lines.index("public_key=" + fields["public_key"])
        > min(
            lines.index("endpoint=" + fields["endpoint"]),
            lines.index("allowed_ip=" + fields["allowed_ip"]),
        )
    ):
        message = "Unexpected AWG witness profile"
        raise RuntimeError(message)
    return "set=1\n" + "\n".join(lines)


def userspace_awg() -> None:
    """Keep the UDP socket on the uplink and move only the real TUN device."""
    conf, address = ROOT / "awg.uapi", ROOT / "awg.address"
    for path in (conf, address):
        protected(path, stat.S_IFREG | 0o600)
    payload = validated_settings(conf.read_text())
    addr = ipaddress.IPv4Interface(address.read_text().strip())
    if addr.network.prefixlen != DEDICATED_PEER_PREFIXLEN or str(addr.ip) == TARGET:
        message = "Expected dedicated client /32"
        raise RuntimeError(message)
    name = "vp" + secrets.token_hex(5)
    ip = "/usr/bin/ip"
    sockpath = Path("/run/amneziawg") / (name + ".sock")

    def request(command: str) -> list[str]:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(2)
            sock.connect(str(sockpath))
            sock.sendall((command + "\n\n").encode())
            reply = b""
            while not reply.endswith(b"\n\n"):
                part = sock.recv(4096)
                if not part or len(reply) > UAPI_REPLY_LIMIT_BYTES:
                    message = "Invalid UAPI response"
                    raise RuntimeError(message)
                reply += part
            rows = reply.decode().splitlines()
            if "errno=0" not in rows:
                message = "Rejected AWG request"
                raise RuntimeError(message)
            return rows

    def epoch() -> int:
        rows = request("get=1")
        key = next(line for line in payload.splitlines() if line.startswith("public_key="))
        if [row for row in rows if row.startswith("public_key=")] != [key]:
            message = "Unexpected AWG peer"
            raise RuntimeError(message)
        (value,) = [
            row.partition("=")[2] for row in rows if row.startswith("last_handshake_time_sec=")
        ]
        return int(value)

    with contextlib.ExitStack() as stack:
        run(ip, "netns", "add", name)
        stack.callback(run, ip, "netns", "del", name)
        proc = subprocess.Popen(
            ["/usr/local/libexec/amneziawg-go-witness", "-f", name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        stack.callback(proc.wait, 3)
        stack.callback(proc.terminate)
        deadline = time.monotonic() + 2
        while not sockpath.is_socket():
            if proc.poll() is not None or time.monotonic() > deadline:
                message = "AWG device unavailable"
                raise RuntimeError(message)
            time.sleep(0.025)
        run(ip, "link", "set", name, "netns", name)
        run(ip, "-n", name, "addr", "add", str(addr), "dev", name)
        request(payload)
        if epoch() != 0:
            message = "Expected fresh AWG device"
            raise RuntimeError(message)
        run(ip, "-n", name, "link", "set", name, "up")
        run(ip, "-n", name, "route", "add", TARGET + "/32", "dev", name)
        run(
            ip,
            "netns",
            "exec",
            name,
            "/usr/bin/ping",
            "-n",
            "-c",
            "1",
            "-W",
            "2",
            TARGET,
        )
        if not 0 <= time.time() - epoch() < FRESH_HANDSHAKE_WINDOW_SECONDS:
            message = "No fresh AWG handshake"
            raise RuntimeError(message)


def main() -> None:
    """Only a dedicated SSH forced command may return this dual-protocol receipt."""
    if os.geteuid() != 0 or os.environ.get("SSH_ORIGINAL_COMMAND") != "verify-fresh-tunnels":
        message = "Unexpected witness invocation"
        raise RuntimeError(message)
    protected(ROOT, stat.S_IFDIR | 0o700)
    peer("wg")
    userspace_awg()
    print("fresh-wg-awg-ok")


if __name__ == "__main__":
    main()
