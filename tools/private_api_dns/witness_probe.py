"""Answer one nonce with fresh hostname-verified mTLS GETs on fixed regional paths."""

import argparse
import base64
import http.client
import json
import socket
import ssl
import subprocess
import tempfile
from pathlib import Path

from .shadow import NAME, SITES
from .witness_statement import statement

READY_OK_STATUS = 200


def ready_response(response: "http.client.HTTPResponse") -> bool:
    """Only a complete, unambiguously framed 200/ok can become a vote."""
    lengths = response.headers.get_all("Content-Length", [])
    encodings = response.headers.get_all("Transfer-Encoding", [])
    if lengths and (lengths != ["2"] or encodings):
        return False
    if encodings and [v.lower() for v in encodings] != ["chunked"]:
        return False
    return response.status == READY_OK_STATUS and response.read(3) == b"ok"


def probe(ctx: "ssl.SSLContext", ip: str, nonce: str) -> bool:
    """One hostname-verified mTLS GET; only a completed ok answers."""
    try:
        with (
            socket.create_connection((ip, 16443), timeout=2) as raw,
            ctx.wrap_socket(raw, server_hostname=NAME) as tls,
        ):
            tls.settimeout(3)
            tls.sendall(
                (
                    "GET /readyz HTTP/1.1\r\n"
                    f"Host: {NAME}\r\n"
                    "Cache-Control: no-cache\r\n"
                    f"X-Socrat-Witness-Challenge: {nonce}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode()
            )
            response = http.client.HTTPResponse(tls)
            response.begin()
            return ready_response(response)
    except (OSError, http.client.HTTPException):
        return False


def server_context(root: Path) -> ssl.SSLContext:
    """Use the pilot server CA and the host Python TLS verification defaults."""
    ctx = ssl.create_default_context(cafile=root / "cluster-ca.pem")
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def answer(
    root: Path, witness: str, generation: int, nonce: str
) -> "dict[str, dict[str, bool] | str]":
    """Probe every region once and answer the challenge with one signature."""
    ready = dict.fromkeys(SITES, False)
    statement(witness, generation, nonce, ready)
    ctx = server_context(root)
    ctx.load_cert_chain(root / "readyz-client.pem")
    for site, ip in SITES.items():
        ready[site] = probe(ctx, ip, nonce)
    with tempfile.NamedTemporaryFile(dir=root) as msg:
        msg.write(statement(witness, generation, nonce, ready))
        msg.flush()
        sig = subprocess.check_output(
            [
                "openssl",
                "pkeyutl",
                "-sign",
                "-rawin",
                "-inkey",
                root / "witness.key",
                "-in",
                msg.name,
            ],
            stderr=subprocess.DEVNULL,
            timeout=4,
        )
    return {"ready": ready, "signature": base64.b64encode(sig).decode()}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("witness", choices=SITES)
    p.add_argument("generation", type=int)
    p.add_argument("nonce")
    a = p.parse_args()
    print(json.dumps(answer(a.root, a.witness, a.generation, a.nonce)))
