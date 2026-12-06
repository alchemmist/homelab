"""Disposable Linux mount+network namespace test of the actual C admission gate."""

import contextlib
import importlib.util
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import NamedTuple, Protocol, cast

CONTEND_SECONDS = 5.0
DIRECT_PASS_SECONDS = 8.0
GATE_EXIT_REVOKED = 126
WITNESS_PORT = 31901
PUBLIC_PORT = 443
NONCE_LEN = 16


class AdmissionModule(Protocol):
    """Typed surface of the staged voter admission gate module."""

    def exclusive(
        self, path: Path, expected: tuple[object, ...]
    ) -> AbstractContextManager[None]:
        """Open the commissioned admission barrier exclusively."""
        ...


class WireModule(Protocol):
    """Typed surface of the staged native-wire verification module."""

    def verify(self, *args: object) -> None:
        """Run the native-wire readmission verification sequence."""
        ...


class PeerModule(Protocol):
    """Typed surface of the staged WireGuard peer rehearsal module."""

    def peer(self, public: str) -> AbstractContextManager[Callable[[], None]]:
        """Provide the WireGuard peer fixture probe for this run."""
        ...


class GateFixture(NamedTuple):
    """Everything the launcher needs to start or probe the admission gate."""

    argv: list[str]
    public: str
    lock: Path
    permit: Path
    identity: tuple[int, int]
    entries: list[tuple[str, int, str]]


def require(condition: object, message: str) -> None:
    """Enforce a rehearsal invariant, failing with the given message."""
    if not condition:
        raise RuntimeError(message)


def report(message: object, *, flush: bool = False) -> None:
    """Emit one rehearsal observation line to stdout."""
    sys.stdout.write(f"{message}\n")
    if flush:
        sys.stdout.flush()


def load_module(name: str, source: Path) -> object:
    """Load one staged single-file module by its path, without a package."""
    spec = importlib.util.spec_from_file_location(name, source)
    if spec is None or spec.loader is None:
        failure = f"cannot stage module {name}"
        raise RuntimeError(failure)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def require_isolated_namespaces() -> None:
    """Fail unless running as disposable Lima root inside isolated namespaces."""
    if socket.gethostname() != "lima-ingress-cni-evening" or os.geteuid() != 0:
        failure = "Disposable Lima root required"
        raise RuntimeError(failure)
    for ns in ("mnt", "net"):
        if Path(f"/proc/1/ns/{ns}").samefile(f"/proc/self/ns/{ns}"):
            failure = "Isolated namespace required"
            raise RuntimeError(failure)


def build_routes() -> Path:
    """Mount private tmpfs roots, stage binaries and write the route file."""
    subprocess.run(["mount", "--make-rprivate", "/"], check=True)
    subprocess.run(["mount", "-t", "tmpfs", "tmpfs", "/usr/local/bin"], check=True)
    exe = Path("/usr/local/bin/traefik")
    shutil.copy2("/run/traefik-image/usr/local/bin/traefik", exe)
    Path("/entry").mkdir(exist_ok=True)
    subprocess.run(["mount", "-t", "tmpfs", "tmpfs", "/entry"], check=True)
    routes = Path("/entry/routes.yaml")
    routes.write_text(
        "udp:\n"
        "  routers:\n"
        "    wg: {entryPoints: [wg], service: wg}\n"
        "    awg: {entryPoints: [awg], service: awg}\n"
        "    ready: {entryPoints: [vpn-udp-443], service: ready}\n"
        "  services:\n"
        "    awg: {loadBalancer: {servers: [{address: '127.0.0.1:31902'}]}}\n"
        "    ready: {loadBalancer: {servers: [{address: '127.0.0.1:31901'}]}}\n"
        "    wg: {loadBalancer: {servers: [{address: '127.0.0.1:31900'}]}}\n"
    )
    return routes


def load_staged_modules() -> tuple[AdmissionModule, WireModule, PeerModule]:
    """Stage the admission gate, native wire and WireGuard peer modules."""
    barrier_module = cast(
        "AdmissionModule", load_module("barrier", Path("/run/voter_admission.py"))
    )
    wire = cast(
        "WireModule", load_module("wire", Path("/", "tmp", "moscow-native-wire.py"))
    )
    peer = cast(
        "PeerModule", load_module("peer", Path("/", "tmp", "moscow-wireguard-peer.py"))
    )
    return barrier_module, wire, peer


def prepare_gate(public: str, entries: list[tuple[str, int, str]]) -> GateFixture:
    """Replace /run, place the gate binary, owner files and entrypoint argv."""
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
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
    subprocess.run(["ip", "addr", "add", public + "/32", "dev", "lo"], check=True)
    identity = lock.stat().st_dev, lock.stat().st_ino
    argv = [
        str(binary),
        "--global.checknewversion=false",
        "--global.sendanonymoususage=false",
        "--providers.file.directory=/entry",
    ]
    argv.extend(
        f"--entrypoints.{name}.address="
        f"{public if name != 'websecure' else '127.0.0.1'}:{port}/{proto}"
        for name, port, proto in entries
    )
    return GateFixture(
        argv=argv,
        public=public,
        lock=lock,
        permit=permit,
        identity=identity,
        entries=entries,
    )


def contend_gate(
    fixture: GateFixture,
    barrier_module: AdmissionModule,
    transaction: contextlib.ExitStack,
) -> None:
    """Hold the barrier while one contender proves a blocked launcher witness."""
    transaction.enter_context(barrier_module.exclusive(fixture.lock, fixture.identity))
    with subprocess.Popen(fixture.argv, stderr=subprocess.PIPE) as contender:

        def contend_done() -> bool:
            """Report whether the contending launcher shows a blocked flock."""
            rows = Path("/proc/locks").read_text().splitlines()
            return any(
                "->" in row
                and "FLOCK" in row
                and f" READ {contender.pid} " in row
                and f":{fixture.lock.stat().st_ino} " in row
                for row in rows
            )

        deadline = time.monotonic() + CONTEND_SECONDS
        while not contend_done():
            if time.monotonic() > deadline:
                contender.kill()
                failure = "No positive blocked launcher witness"
                raise RuntimeError(failure)
            time.sleep(0.02)
        fixture.permit.unlink()
        transaction.close()
        _, err = contender.communicate(timeout=3)
        require(
            contender.returncode == GATE_EXIT_REVOKED
            and b"admission revoked before bind" in err,
            "revoked permit must abort the launcher with the witness message",
        )


def bind_free_entries(fixture: GateFixture) -> None:
    """Bind every commissioned entrypoint to prove the gate released the ports."""
    for name, port, proto in fixture.entries:
        with socket.socket(
            type=socket.SOCK_STREAM if proto == "tcp" else socket.SOCK_DGRAM
        ) as sock:
            sock.bind((fixture.public if name != "websecure" else "127.0.0.1", port))


def direct_pass(fixture: GateFixture, probe: Callable[[], None]) -> None:
    """Admit one direct launch, prove forwarded UDP, then revoke the permit."""
    fixture.permit.touch(mode=0o644)
    proc = subprocess.Popen(
        fixture.argv,
        cwd="/",
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + DIRECT_PASS_SECONDS
        # Observe the same provider snapshot forwarding a datagram before
        # the single acceptance handshake; open sockets alone do not suffice.
        with (
            socket.socket(type=socket.SOCK_DGRAM) as witness,
            socket.socket(type=socket.SOCK_DGRAM) as sender,
        ):
            witness.bind(("127.0.0.1", WITNESS_PORT))
            witness.settimeout(0.1)
            nonce = secrets.token_bytes(NONCE_LEN)
            while time.monotonic() < deadline and proc.poll() is None:
                sender.sendto(nonce, (fixture.public, PUBLIC_PORT))
                try:
                    payload, _ = witness.recvfrom(1024)
                except TimeoutError:
                    continue
                if payload == nonce:
                    break
            else:
                failure = "Dynamic UDP routes did not become ready"
                raise RuntimeError(failure)
        probe()
    finally:
        fixture.permit.unlink()
        proc.terminate()
        proc.wait(timeout=15)


def main() -> None:
    """Drive the full admission-race rehearsal against the real C gate."""
    require_isolated_namespaces()
    build_routes()
    barrier_module, wire, peer = load_staged_modules()
    public = "91.189.82.238"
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
    fixture = prepare_gate(public, entries)
    with contextlib.ExitStack() as transaction:
        contend_gate(fixture, barrier_module, transaction)
        bind_free_entries(fixture)
        probe = transaction.enter_context(peer.peer(public))
        direct_pass(fixture, probe)
        Path("/run/coord").mkdir()
        session: subprocess.Popen[bytes] | None = None

        def acquire_return() -> None:
            """Take the staged SSH transition claim on the fixture server."""
            nonlocal session
            holder = subprocess.Popen(
                [
                    "python3",
                    "-c",
                    "import sys,runpy,pathlib;sys.exit(runpy.run_path("
                    "'/tmp/transition-lock-v2.py')['serve'](pathlib.Path("
                    "'/run/coord'),'socrat-4',sys.stdin.buffer,sys.stdout.buffer))",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
            )
            stdin, stdout = holder.stdin, holder.stdout
            if stdin is None or stdout is None:
                failure = "coordinator session pipes missing"
                raise RuntimeError(failure)
            transaction.callback(stdin.close)
            transaction.callback(holder.wait, 5)
            require(
                stdout.readline() == b"LOCKED\n",
                "coordinator session must publish the LOCKED witness",
            )
            session = holder

        wire.verify(
            public,
            entries,
            barrier_module.exclusive,
            fixture.lock,
            fixture.identity,
            probe,
            acquire_return,
        )
        holder = session
        if holder is None:
            failure = "coordinator session must exist after verify"
            raise RuntimeError(failure)
        require(holder.poll() is None, "coordinator session must stay alive")
        direct_pass(fixture, probe)

        def commit_session() -> None:
            """Release the coordinator claim and confirm the orderly shutdown."""
            stdin, stdout = holder.stdin, holder.stdout
            if stdin is None or stdout is None:
                failure = "coordinator session closed before commit"
                raise RuntimeError(failure)
            stdin.write(b"COMMIT\n")
            stdin.flush()
            require(
                stdout.readline() == b"RELEASED\n" and holder.wait(5) == 0,
                "coordinator must release after the committed readmission",
            )

        commit_session()
        require(
            not Path("/run/coord/transition.claim").exists(),
            "transition claim file must be gone after commit",
        )
    report(
        "Fresh WireGuard and AmneziaWG tunnel payload passed via Traefik, native "
        "Xray, then readmitted Traefik"
    )


if __name__ == "__main__":
    main()
