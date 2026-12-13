"""Exercise stage_leaf against three disposable loopback mTLS backends only.

Run with the reviewed stage_leaf.py alongside this fixture, Python 3.11+,
OpenSSL 3 and curl with the OpenSSL backend. Never reads the pilot directory.
"""

import argparse
import hashlib
import http.server
import os
import ssl
import subprocess
import tempfile
import threading
from contextlib import ExitStack
from pathlib import Path

import stage_leaf as gate


def openssl(*args: str) -> bytes:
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
    return hashlib.sha256(data).hexdigest()


def trial(root: Path, region: str, stack: ExitStack) -> None:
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
    sni = []
    ctx.set_servername_callback(lambda _, name, __: sni.append(name))
    seen = []
    unhealthy = set()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            port = self.server.server_port
            if self.path != "/readyz" or self.headers.get("Host") != gate.NAME + ":6443":
                self.send_error(400)
                return
            seen.append((port, digest(self.connection.getpeercert(binary_form=True))))
            self.send_response(503 if port in unhealthy else 200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

    ports = {}
    for ip in gate.BACKENDS:
        server = stack.enter_context(http.server.HTTPServer(("127.0.0.1", 0), Handler))
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        worker = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        stack.callback(worker.join, 2)
        stack.callback(server.shutdown)
        ports[ip] = server.server_port
    original = gate.run

    def loopback(args):
        if args[0] == "openssl":
            return original(args)
        if args[0] != "curl" or args[-1] != f"https://{gate.NAME}:6443/readyz":
            raise ValueError("unexpected transport")
        i = args.index("--resolve")
        ip = args[i + 1].split(":")[-1]
        return original(
            [*args[:i], "--connect-to", f"{gate.NAME}:6443:127.0.0.1:{ports[ip]}", *args[i + 2 :]]
        )

    stack.callback(setattr, gate, "run", original)
    gate.run = loopback
    active = root / "readyz-client.pem"

    def candidate():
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("region", choices=("home", "moscow", "nl"))
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("assertions required")
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as work, ExitStack() as stack:
        root = Path(work).resolve()
        stack.callback(os.chdir, Path.cwd())
        os.chdir(root)
        trial(root, args.region, stack)
    assert not root.exists()
    print(args.region, "first=3/3 third_503=preserved renewal=3/3 backup=verified cleanup=ok")
