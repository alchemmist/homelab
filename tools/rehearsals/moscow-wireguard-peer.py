#!/usr/bin/env python3
"""Synthetic WireGuard peers in two disposable namespaces; keys never leave memory."""

import base64
import contextlib
import socket
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path

LAB_AWG = str(Path("/", "tmp", "lab-awg"))


def require(condition: object, message: str) -> None:
    """Enforce a rehearsal invariant, failing with the given message."""
    if not condition:
        raise RuntimeError(message)


def command(*args: str, data: bytes | None = None) -> bytes:
    """Run one fixture command and return its raw stdout."""
    return subprocess.check_output(args, input=data, stderr=subprocess.PIPE, timeout=10)


def uapi(name: str, payload: str) -> list[bytes]:
    """Send one UAPI request over the AWG control socket and return the reply."""
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(3)
        sock.connect(f"/run/amneziawg/{name}.sock")
        sock.sendall((payload + "\n\n").encode())
        data = b""
        while not data.endswith(b"\n\n"):
            part = sock.recv(2048)
            if not part:
                failure = "incomplete AWG control response"
                raise RuntimeError(failure)
            data += part
        if b"errno=0\n" not in data:
            failure = "AWG configuration rejected"
            raise RuntimeError(failure)
        return data.splitlines()


def awg_exchange(
    public: str, client: list[str], observe: Callable[[list[str]], None] | None = None
) -> None:
    """Use new userspace devices and keys for each mode; never print UAPI payloads."""

    def await_socket(name: str, proc: subprocess.Popen[bytes], timeout: float) -> None:
        """Block until the AWG control socket exists or the device dies."""
        deadline = time.monotonic() + timeout
        while not Path(f"/run/amneziawg/{name}.sock").is_socket():
            if proc.poll() is not None or time.monotonic() > deadline:
                failure = "AWG device unavailable"
                raise RuntimeError(failure)
            time.sleep(0.02)

    def build_payload(index: int, listen: str, allowed: str) -> str:
        """Assemble one UAPI set request bound to the generated keys."""
        value = (
            f"set=1\n"
            f"private_key={base64.b64decode(priv[index]).hex()}\n"
            f"params_placeholder\n"
            f"listen_port={listen}\n"
            f"public_key={pub[1 - index]}\n"
            f"allowed_ip={allowed}"
        )
        return value.replace("params_placeholder", params)

    params = "jc=3\njmin=30\njmax=60\ns1=17\ns2=23\nh1=10101\nh2=20202\nh3=30303\nh4=40404"
    priv = [command("wg", "genkey") for _ in range(2)]
    pub = [base64.b64decode(command("wg", "pubkey", data=k)).hex() for k in priv]
    with contextlib.ExitStack() as stack:
        for i, (name, prefix) in enumerate((("awgs", []), ("awgc", client))):
            proc = subprocess.Popen(
                [*prefix, LAB_AWG, "-f", name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            stack.callback(proc.wait, 5)
            stack.callback(proc.terminate)
            await_socket(name, proc, 3)
            payload = build_payload(i, "31902" if i == 0 else "0", f"198.18.12.{2 - i}/32")
            if i:
                payload += f"\nendpoint={public}:32086"
            uapi(name, payload)
            command(*prefix, "ip", "addr", "add", f"198.18.12.{1 + i}/24", "dev", name)
            command(*prefix, "ip", "link", "set", name, "up")
        command(*client, "ping", "-n", "-c", "1", "-W", "3", "198.18.12.1")
        for name in ("awgs", "awgc"):
            require(
                any(
                    line.startswith(b"last_handshake_time_sec=") and int(line.split(b"=")[1]) > 0
                    for line in uapi(name, "get=1")
                ),
                f"peer {name} should complete a live AWG handshake",
            )

        if observe:
            observe(client)


@contextlib.contextmanager
def peer(public: str) -> Iterator[Callable[[], None]]:
    """Yield a probe inside a private disposable Lima network namespace."""
    if socket.gethostname() != "lima-ingress-cni-evening" or Path("/proc/self/ns/net").samefile(
        "/proc/1/ns/net"
    ):
        failure = "private Lima namespace required"
        raise RuntimeError(failure)
    proc = subprocess.Popen(["unshare", "--net", "sleep", "300"])
    try:
        deadline = time.monotonic() + 3
        while Path("/proc/self/ns/net").samefile(f"/proc/{proc.pid}/ns/net"):
            if time.monotonic() > deadline:
                failure = "client namespace missing"
                raise RuntimeError(failure)
            time.sleep(0.01)
        client = ["nsenter", "-t", str(proc.pid), "-n", "--"]
        command("ip", "link", "add", "uplink", "type", "veth", "peer", "name", "downlink")
        command("ip", "link", "set", "downlink", "netns", str(proc.pid))
        command("ip", "addr", "add", "192.0.2.1/30", "dev", "uplink")
        command("ip", "link", "set", "uplink", "up")
        command(*client, "ip", "addr", "add", "192.0.2.2/30", "dev", "downlink")
        command(*client, "ip", "link", "set", "downlink", "up")
        command(*client, "ip", "link", "set", "lo", "up")
        command(*client, "ip", "route", "add", public + "/32", "via", "192.0.2.1")

        def setup(prefix: list[str], addr: str) -> None:
            """Create the synthetic wgtest interface in the given namespace."""
            command(*prefix, "ip", "link", "add", "wgtest", "type", "wireguard")
            command(*prefix, "ip", "addr", "add", addr + "/24", "dev", "wgtest")
            command(*prefix, "ip", "link", "set", "wgtest", "up")

        setup([], "198.18.11.1")
        setup(client, "198.18.11.2")
        private = command("wg", "genkey")
        pub = command("wg", "pubkey", data=private).decode().strip()
        command(
            "wg",
            "set",
            "wgtest",
            "private-key",
            "/dev/stdin",
            "listen-port",
            "31900",
            data=private,
        )

        def probe(observe: Callable[[list[str]], None] | None = None) -> None:
            """Provision fresh peers and optionally sample payloads while both are active."""
            secret = command("wg", "genkey")
            pk = command("wg", "pubkey", data=secret).decode().strip()
            command("wg", "set", "wgtest", "peer", pk, "allowed-ips", "198.18.11.2/32")
            command(
                *client,
                "wg",
                "set",
                "wgtest",
                "private-key",
                "/dev/stdin",
                "peer",
                pub,
                "allowed-ips",
                "198.18.11.1/32",
                "endpoint",
                f"{public}:32085",
                data=secret,
            )
            command(*client, "ping", "-n", "-c", "1", "-W", "3", "198.18.11.1")
            require(
                int(command("wg", "show", "wgtest", "latest-handshakes").split()[-1]) > 0,
                "the WireGuard peer should complete a live handshake",
            )
            awg_exchange(public, client, observe)
            command("wg", "set", "wgtest", "peer", pk, "remove")
            command(*client, "wg", "set", "wgtest", "peer", pub, "remove")

        yield probe
    finally:
        proc.terminate()
        proc.wait()


if __name__ == "__main__":
    with peer("91.189.82.238") as verify:
        try:
            verify()
        finally:
            command("ip", "link", "del", "wgtest")
