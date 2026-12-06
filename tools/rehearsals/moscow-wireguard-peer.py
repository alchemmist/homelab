"""Synthetic WireGuard peers in two disposable namespaces; keys never leave memory."""

import contextlib
import os
import socket
import subprocess
import time


def command(*args, data=None):
    return subprocess.check_output(args, input=data, stderr=subprocess.PIPE, timeout=10)


def awg_exchange(public, client):
    """Use new userspace devices and keys for each mode; never print UAPI payloads."""
    import base64
    from pathlib import Path

    def uapi(name, payload):
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(3)
            sock.connect(f"/run/amneziawg/{name}.sock")
            sock.sendall((payload + "\n\n").encode())
            data = b""
            while not data.endswith(b"\n\n"):
                part = sock.recv(2048)
                if not part:
                    raise RuntimeError("incomplete AWG control response")
                data += part
            if b"errno=0\n" not in data:
                raise RuntimeError("AWG configuration rejected")
            return data.splitlines()

    params = (
        "jc=3\njmin=30\njmax=60\ns1=17\ns2=23\nh1=10101\nh2=20202\nh3=30303\nh4=40404"
    )
    priv = [command("wg", "genkey") for _ in range(2)]
    pub = [base64.b64decode(command("wg", "pubkey", data=k)).hex() for k in priv]
    with contextlib.ExitStack() as stack:
        for i, (name, prefix) in enumerate((("awgs", []), ("awgc", client))):
            proc = subprocess.Popen(
                [*prefix, "/tmp/lab-awg", "-f", name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            stack.callback(proc.wait, 5)
            stack.callback(proc.terminate)
            deadline = time.monotonic() + 3
            while not Path(f"/run/amneziawg/{name}.sock").is_socket():
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("AWG device unavailable")
                time.sleep(0.02)
            payload = f"set=1\nprivate_key={base64.b64decode(priv[i]).hex()}\n{params}\nlisten_port={31902 if i == 0 else 0}\npublic_key={pub[1 - i]}\nallowed_ip=198.18.12.{2 - i}/32"
            if i:
                payload += f"\nendpoint={public}:32086"
            uapi(name, payload)
            command(*prefix, "ip", "addr", "add", f"198.18.12.{1 + i}/24", "dev", name)
            command(*prefix, "ip", "link", "set", name, "up")
        command(*client, "ping", "-n", "-c", "1", "-W", "3", "198.18.12.1")
        for name in ("awgs", "awgc"):
            assert any(
                line.startswith(b"last_handshake_time_sec=")
                and int(line.split(b"=")[1]) > 0
                for line in uapi(name, "get=1")
            )


@contextlib.contextmanager
def peer(public):
    if socket.gethostname() != "lima-ingress-cni-evening" or os.path.samefile(
        "/proc/self/ns/net", "/proc/1/ns/net"
    ):
        raise RuntimeError("private Lima namespace required")
    proc = subprocess.Popen(["unshare", "--net", "sleep", "300"])
    try:
        deadline = time.monotonic() + 3
        while os.path.samefile("/proc/self/ns/net", f"/proc/{proc.pid}/ns/net"):
            if time.monotonic() > deadline:
                raise RuntimeError("client namespace missing")
            time.sleep(0.01)
        client = ["nsenter", "-t", str(proc.pid), "-n", "--"]
        command(
            "ip", "link", "add", "uplink", "type", "veth", "peer", "name", "downlink"
        )
        command("ip", "link", "set", "downlink", "netns", str(proc.pid))
        command("ip", "addr", "add", "192.0.2.1/30", "dev", "uplink")
        command("ip", "link", "set", "uplink", "up")
        command(*client, "ip", "addr", "add", "192.0.2.2/30", "dev", "downlink")
        command(*client, "ip", "link", "set", "downlink", "up")
        command(*client, "ip", "link", "set", "lo", "up")
        command(*client, "ip", "route", "add", public + "/32", "via", "192.0.2.1")

        def setup(prefix, addr):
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

        def probe():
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
            assert (
                int(command("wg", "show", "wgtest", "latest-handshakes").split()[-1])
                > 0
            )
            command("wg", "set", "wgtest", "peer", pk, "remove")
            command(*client, "wg", "set", "wgtest", "peer", pub, "remove")
            awg_exchange(public, client)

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
