"""Exercise stage_leaf against three disposable loopback mTLS backends only.

Run with the reviewed stage_leaf.py alongside this fixture, Python 3.11+,
OpenSSL 3 and curl with the OpenSSL backend. Never reads the pilot directory.
"""

import argparse
import base64
import hashlib
import http.server
import os
import secrets
import socket
import ssl
import subprocess
import tempfile
import threading
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import patch

import stage_leaf as gate

if TYPE_CHECKING:
    from typing import override
else:

    def override(method: object) -> object:
        """Keep the type marker independent of the standalone host Python version."""
        return method


def openssl(*args: str) -> bytes:
    """Return the output of one disposable certificate operation."""
    return subprocess.check_output(["openssl", *args], stderr=subprocess.DEVNULL, timeout=8)


def issue(label: str, cn: str, signer: str) -> None:
    """Use separate client and server chains; no system CA installation."""
    openssl(
        "req",
        "-new",
        "-newkey",
        "ec",
        "-pkeyopt",
        "ec_paramgen_curve:prime256v1",
        "-nodes",
        "-subj",
        f"/CN={cn}",
        "-keyout",
        label + ".key",
        "-out",
        label + ".csr",
    )
    usage = "serverAuth\nsubjectAltName=DNS:" + gate.NAME if signer == "cluster" else "clientAuth"
    Path("extensions").write_text(
        "basicConstraints=CA:FALSE\nkeyUsage=digitalSignature\nextendedKeyUsage=" + usage + "\n"
    )
    openssl(
        "x509",
        "-req",
        "-in",
        label + ".csr",
        "-CA",
        signer + "-ca.pem",
        "-CAkey",
        signer + "-ca.key",
        "-CAcreateserial",
        "-days",
        "1",
        "-extfile",
        "extensions",
        "-out",
        label + ".crt",
    )


def digest(data: bytes) -> str:
    """Compute the expected SHA-256 identity of fixture bytes."""
    return hashlib.sha256(data).hexdigest()


def witness_trial(
    root: Path,
    region: str,
    ports: dict[str, int],
    seen: list[tuple[int, str]],
    unhealthy: set[int],
    expected: list[tuple[int, str]],
    challenges: list[str],
    stack: ExitStack,
) -> None:
    """Use disposable Ed25519 keys and route only the witness socket to loopback."""
    if TYPE_CHECKING:
        from tools.private_api_dns import witness_probe as probe
        from tools.private_api_dns.shadow import SITES
        from tools.private_api_dns.witness_statement import statement
    else:
        from private_api_dns import witness_probe as probe
        from private_api_dns.shadow import SITES
        from private_api_dns.witness_statement import statement

    destinations = dict(zip(SITES.values(), ports.values(), strict=True))

    def dial(address: tuple[str, int], timeout: float) -> socket.socket:
        ip, port = address
        if port != 16443:
            raise ValueError("unexpected witness port")
        return socket.create_connection(("127.0.0.1", destinations[ip]), timeout=timeout)

    stack.enter_context(patch.object(probe, "socket", SimpleNamespace(create_connection=dial)))
    openssl("genpkey", "-algorithm", "ED25519", "-out", "witness.key")
    openssl("pkey", "-in", "witness.key", "-pubout", "-out", "witness.pub")
    verify = (
        "pkeyutl",
        "-verify",
        "-rawin",
        "-pubin",
        "-inkey",
        "witness.pub",
        "-in",
        "report",
        "-sigfile",
        "signature",
    )
    for down in (None, "home", "moscow", "nl", None):
        seen.clear()
        challenges.clear()
        unhealthy.clear()
        if down:
            unhealthy.add(destinations[SITES[down]])
        nonce = secrets.token_hex(32)
        report = probe.answer(root, region, 1, nonce)
        ready = {site: site != down for site in SITES}
        assert report["ready"] == ready and seen == expected and challenges == [nonce] * 3
        signature = report["signature"]
        assert isinstance(signature, str)
        Path("signature").write_bytes(base64.b64decode(signature, validate=True))
        Path("report").write_bytes(statement(region, 1, nonce, ready))
        openssl(*verify)
        Path("report").write_bytes(statement(region, 1, secrets.token_hex(32), ready))
        try:
            openssl(*verify)
        except subprocess.CalledProcessError as exc:
            assert exc.returncode == 1
        else:
            raise AssertionError("signature accepted for another challenge")


def trial(root: Path, region: str, stack: ExitStack, *, witness: bool) -> None:
    """Exercise initial installation, rejected renewal and atomic replacement."""
    for ca in ("cluster-ca", "client-ca"):
        openssl(
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=fixture-" + ca,
            "-addext",
            "basicConstraints=critical,CA:TRUE",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
            "-keyout",
            ca + ".key",
            "-out",
            ca + ".pem",
        )
    issue("server", "server", "cluster")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain("server.crt", "server.key")
    ctx.load_verify_locations("client-ca.pem")
    ctx.verify_mode = ssl.CERT_REQUIRED
    sni: list[str | None] = []
    ctx.set_servername_callback(lambda _, name, __: sni.append(name))
    seen: list[tuple[int, str]] = []
    unhealthy: set[int] = set()
    challenges: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        @override
        def log_message(self, *args: object, **kwargs: object) -> None:
            pass

        def do_GET(self) -> None:
            assert isinstance(self.server, http.server.HTTPServer)
            port = self.server.server_port
            challenge = self.headers.get("X-Socrat-Witness-Challenge")
            if challenge:
                challenges.append(challenge)
            authority = gate.NAME if challenge else gate.NAME + ":6443"
            if self.path != "/readyz" or self.headers.get("Host") != authority:
                self.send_error(400)
                return
            seen.append((port, digest(self.connection.getpeercert(binary_form=True))))
            self.send_response(503 if port in unhealthy else 200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

    ports: dict[str, int] = {}
    for ip in gate.BACKENDS:
        server = stack.enter_context(http.server.HTTPServer(("127.0.0.1", 0), Handler))
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        worker = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        stack.callback(worker.join, 2)
        stack.callback(server.shutdown)
        ports[ip] = server.server_port
    original = gate.run

    def loopback(args: list[str | Path]) -> bytes:
        if args[0] == "openssl":
            return original(args)
        if args[0] != "curl" or args[-1] != f"https://{gate.NAME}:6443/readyz":
            raise ValueError("unexpected transport")
        i = args.index("--resolve")
        destination = args[i + 1]
        assert isinstance(destination, str)
        ip = destination.split(":")[-1]
        return original(
            [*args[:i], "--connect-to", f"{gate.NAME}:6443:127.0.0.1:{ports[ip]}", *args[i + 2 :]]
        )

    stack.enter_context(patch.object(gate, "run", loopback))
    active = root / "readyz-client.pem"

    def candidate() -> tuple[str, list[tuple[int, str]]]:
        issue("candidate", "socrat-api-readyz-" + region, "client")
        der = openssl("x509", "-in", "candidate.crt", "-outform", "DER")
        return digest(Path("candidate.crt").read_bytes()), [
            (p, digest(der)) for p in ports.values()
        ]

    first, expected = candidate()
    old = gate.stage(root, region, "absent", first)
    assert seen == expected and digest(active.read_bytes()) == old
    second, expected = candidate()
    seen.clear()
    unhealthy.add(ports[gate.BACKENDS[-1]])
    try:
        gate.stage(root, region, old, second)
    except subprocess.CalledProcessError as exc:
        assert exc.returncode == 22
    else:
        raise AssertionError("503 accepted")
    assert (
        seen == expected
        and digest(active.read_bytes()) == old
        and not list(root.glob("previous-*"))
    )
    seen.clear()
    unhealthy.clear()
    new = gate.stage(root, region, old, second)
    assert seen == expected and new != old and digest(active.read_bytes()) == new
    assert digest((root / f"previous-{old}.pem").read_bytes()) == old
    assert sni == [gate.NAME] * 9
    if witness:
        witness_trial(root, region, ports, seen, unhealthy, expected, challenges, stack)
        assert sni == [gate.NAME] * 24


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("region", choices=("home", "moscow", "nl"))
    parser.add_argument(
        "--witness",
        action="store_true",
        help="Also stage the private_api_dns package beside this file",
    )
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("assertions required")
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as work, ExitStack() as stack:
        root = Path(work).resolve()
        stack.callback(os.chdir, Path.cwd())
        os.chdir(root)
        trial(root, args.region, stack, witness=args.witness)
    assert not root.exists()
    if args.witness:
        print(
            args.region, "fixture_signatures=5 wrong_challenges_rejected=5 renewed_peer_checks=15"
        )
    print(args.region, "first=3/3 third_503=preserved renewal=3/3 backup=verified cleanup=ok")
