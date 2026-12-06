"""Disposable Linux mount+network namespace test of the actual C admission gate."""

import contextlib
import os
import socket
import subprocess
import time
from pathlib import Path


def main():
    if socket.gethostname() != "lima-ingress-cni-evening" or os.geteuid() != 0:
        raise RuntimeError("Disposable Lima root required")
    for ns in ("mnt", "net"):
        if os.path.samefile(f"/proc/1/ns/{ns}", f"/proc/self/ns/{ns}"):
            raise RuntimeError("Isolated namespace required")
    subprocess.run(["mount", "--make-rprivate", "/"], check=True)
    subprocess.run(["mount", "-t", "tmpfs", "tmpfs", "/usr/local/bin"], check=True)
    exe = Path("/usr/local/bin/traefik")
    import shutil

    shutil.copy2("/run/traefik-image/usr/local/bin/traefik", exe)
    Path("/entry").mkdir(exist_ok=True)
    subprocess.run(["mount", "-t", "tmpfs", "tmpfs", "/entry"], check=True)
    Path("/entry/routes.yaml").write_text(
        "udp:\n  routers:\n    wg: {entryPoints: [wg], service: wg}\n    awg: {entryPoints: [awg], service: awg}\n    ready: {entryPoints: [vpn-udp-443], service: ready}\n  services:\n    awg: {loadBalancer: {servers: [{address: '127.0.0.1:31902'}]}}\n    ready: {loadBalancer: {servers: [{address: '127.0.0.1:31901'}]}}\n    wg: {loadBalancer: {servers: [{address: '127.0.0.1:31900'}]}}\n"
    )
    # Stage the candidate module before replacing /run inside this namespace.
    import importlib.util

    spec = importlib.util.spec_from_file_location("barrier", "/run/voter_admission.py")
    barrier_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(barrier_module)
    wire_spec = importlib.util.spec_from_file_location(
        "wire", "/tmp/moscow-native-wire.py"
    )
    wire = importlib.util.module_from_spec(wire_spec)
    wire_spec.loader.exec_module(wire)
    peer_spec = importlib.util.spec_from_file_location(
        "peer", "/tmp/moscow-wireguard-peer.py"
    )
    peer = importlib.util.module_from_spec(peer_spec)
    peer_spec.loader.exec_module(peer)

    shutil.copy2("/run/relay-image/app/bin/xray-linux-arm64", "/usr/local/bin/lab-xray")
    gate = Path("/run/direct-voter-gate").read_bytes()
    subprocess.run(["mount", "-t", "tmpfs", "tmpfs", "/run"], check=True)
    binary = Path("/run/gate")
    binary.write_bytes(gate)
    binary.chmod(0o755)
    owner = Path("/run/vpn-owner")
    owner.mkdir()
    lock = owner / "admission.lock"
    lock.touch(mode=0o444)
    permit = owner / "direct"
    permit.touch(mode=0o644)
    public = "91.189.82.238"
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
    subprocess.run(["ip", "addr", "add", public + "/32", "dev", "lo"], check=True)
    entries = [
        ("web", 80, "tcp"),
        ("sharedweb", 443, "tcp"),
        ("dns-tcp", 32053, "tcp"),
        ("vpn-tcp-a", 32083, "tcp"),
        ("vpn-tcp-b", 32084, "tcp"),
        ("vpn-udp-443", 443, "udp"),
        ("wg", 32085, "udp"),
        ("awg", 32086, "udp"),
        ("websecure", 49544, "tcp"),
    ]
    argv = [
        str(binary),
        "--global.checknewversion=false",
        "--global.sendanonymoususage=false",
        "--providers.file.directory=/entry",
    ] + [
        f"--entrypoints.{name}.address={public if name != 'websecure' else '127.0.0.1'}:{port}/{proto}"
        for name, port, proto in entries
    ]
    identity = lock.stat().st_dev, lock.stat().st_ino
    with contextlib.ExitStack() as transaction:
        transaction.enter_context(barrier_module.exclusive(lock, identity))
        with subprocess.Popen(argv, stderr=subprocess.PIPE) as contender:
            deadline = time.monotonic() + 5
            while True:
                rows = Path("/proc/locks").read_text().splitlines()
                if any(
                    "->" in row
                    and "FLOCK" in row
                    and f" READ {contender.pid} " in row
                    and f":{lock.stat().st_ino} " in row
                    for row in rows
                ):
                    break
                if time.monotonic() > deadline:
                    contender.kill()
                    raise RuntimeError("No positive blocked launcher witness")
                time.sleep(0.02)
            permit.unlink()
            transaction.close()
            _, err = contender.communicate(timeout=3)
            assert (
                contender.returncode == 126 and b"admission revoked before bind" in err
            )
        for name, port, proto in entries:
            with socket.socket(
                type=socket.SOCK_STREAM if proto == "tcp" else socket.SOCK_DGRAM
            ) as sock:
                sock.bind((public if name != "websecure" else "127.0.0.1", port))
        probe = transaction.enter_context(peer.peer(public))

        def direct():
            permit.touch(mode=0o644)
            proc = subprocess.Popen(
                argv, cwd="/", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            try:
                deadline = time.monotonic() + 8
                # Observe the same provider snapshot forwarding a datagram before
                # the single acceptance handshake; open sockets alone do not suffice.
                with (
                    socket.socket(type=socket.SOCK_DGRAM) as witness,
                    socket.socket(type=socket.SOCK_DGRAM) as sender,
                ):
                    witness.bind(("127.0.0.1", 31901))
                    witness.settimeout(0.1)
                    import secrets

                    nonce = secrets.token_bytes(16)
                    while time.monotonic() < deadline and proc.poll() is None:
                        sender.sendto(nonce, (public, 443))
                        try:
                            payload, _ = witness.recvfrom(1024)
                        except TimeoutError:
                            continue
                        if payload == nonce:
                            break
                    else:
                        raise RuntimeError("Dynamic UDP routes did not become ready")
                probe()
            finally:
                permit.unlink()
                proc.terminate()
                proc.wait(timeout=15)

        direct()
        Path("/run/coord").mkdir()
        session = None

        def acquire_return():
            nonlocal session
            session = subprocess.Popen(
                [
                    "python3",
                    "-c",
                    "import sys,runpy,pathlib;sys.exit(runpy.run_path('/tmp/transition-lock-v2.py')['serve'](pathlib.Path('/run/coord'),'socrat-4',sys.stdin.buffer,sys.stdout.buffer))",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
            )
            transaction.callback(session.wait, 5)
            transaction.callback(session.stdin.close)
            assert session.stdout.readline() == b"LOCKED\n"

        wire.verify(
            public,
            entries,
            barrier_module.exclusive,
            lock,
            identity,
            probe,
            acquire_return,
        )
        assert session.poll() is None
        direct()
        session.stdin.write(b"COMMIT\n")
        session.stdin.flush()
        assert session.stdout.readline() == b"RELEASED\n" and session.wait(5) == 0
        assert not Path("/run/coord/transition.claim").exists()
    print(
        "Fresh WireGuard and AmneziaWG tunnel payload passed via Traefik, native Xray, then readmitted Traefik"
    )


if __name__ == "__main__":
    main()
