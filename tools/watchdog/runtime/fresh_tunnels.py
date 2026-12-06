"""Independent root-only WG/AWG payload witness; provision dedicated peers separately."""

import ipaddress
import os
import secrets
import stat
import subprocess
import time
from pathlib import Path


ROOT = Path("/etc/homelab-vpn-tunnel-witness")
TARGET = "1.1.1.1"


def run(*args: str) -> str:
    """Never include tool output or client material in failure reports."""
    result = subprocess.run(args, capture_output=True, timeout=4, check=False)
    if result.returncode:
        raise RuntimeError("Witness operation failed")
    return result.stdout.decode().strip()


def protected(path: Path, mode: int) -> None:
    """Accept only the provisioned root-owned directory or private regular file."""
    st = path.lstat()
    if (
        st.st_uid != 0
        or st.st_mode != mode
        or (stat.S_ISREG(mode) and st.st_nlink != 1)
    ):
        raise RuntimeError("Untrusted witness provisioning")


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
    if addr.network.prefixlen != 32 or str(addr.ip) == TARGET:
        raise RuntimeError("Expected dedicated client /32")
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
        if len(endpoints) != 2 or endpoints[1] != f"91.189.82.238:{port}":
            raise RuntimeError("Unexpected public VPN peer")
        if run(*prefix, "show", name, "latest-handshakes").split() != [
            endpoints[0],
            "0",
        ]:
            raise RuntimeError("Expected a new peer session")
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
        if key != endpoints[0] or not 0 <= time.time() - int(epoch) < 10:
            raise RuntimeError("No fresh handshake")
    finally:
        run(ip, "netns", "del", name)


def main() -> None:
    """Only a dedicated SSH forced command may return this dual-protocol receipt."""
    if (
        os.geteuid() != 0
        or os.environ.get("SSH_ORIGINAL_COMMAND") != "verify-fresh-tunnels"
    ):
        raise RuntimeError("Unexpected witness invocation")
    protected(ROOT, stat.S_IFDIR | 0o700)
    for protocol in ("wg", "awg"):
        peer(protocol)
    print("fresh-wg-awg-ok")


if __name__ == "__main__":
    main()
