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
    exe.write_text(
        "#!/usr/bin/python3\nimport os,socket,time\nassert int(os.environ['LISTEN_PID'])==os.getpid()\nassert int(os.environ['LISTEN_FDS'])==9\nassert all(socket.socket(fileno=i).detach()==i for i in range(3,12))\nprint('ready',flush=True)\ntime.sleep(30)\n"
    )
    exe.chmod(0o755)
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
    import shutil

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
        wire.verify(public, entries, barrier_module.exclusive, lock, identity)
        permit.touch(mode=0o644)
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE)
        try:
            import select

            assert (
                select.select([proc.stdout], [], [], 5)[0]
                and proc.stdout.readline() == b"ready\n"
            )
            transaction.enter_context(barrier_module.exclusive(lock, identity))
            with socket.create_connection((public, 443), timeout=1):
                pass
        finally:
            proc.kill()
            proc.wait()
    print(
        "Blocked launcher rejected before bind; all nine addresses free; readmitted owner inherited nine sockets"
    )


if __name__ == "__main__":
    main()
