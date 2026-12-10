"""Answer one nonce with fresh hostname-verified mTLS GETs on fixed regional paths."""

import argparse
import base64
import http.client
import json
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile

from .shadow import NAME, SITES
from .witness_statement import statement


def probe(ctx, ip, nonce):
    try:
        with (
            socket.create_connection((ip, 16443), timeout=2) as raw,
            ctx.wrap_socket(raw, server_hostname=NAME) as tls,
        ):
            tls.settimeout(3)
            tls.sendall(
                f"GET /readyz HTTP/1.1\r\nHost: {NAME}\r\nCache-Control: no-cache\r\nX-Socrat-Witness-Challenge: {nonce}\r\nConnection: close\r\n\r\n".encode()
            )
            response = http.client.HTTPResponse(tls)
            response.begin()
            return response.status == 200 and response.read(3) == b"ok"
    except (OSError, http.client.HTTPException):
        return False


def answer(root, witness, generation, nonce):
    ready = dict.fromkeys(SITES, False)
    statement(witness, generation, nonce, ready)
    ctx = ssl.create_default_context(cafile=root / "cluster-ca.pem")
    ctx.load_cert_chain(root / "readyz-client.pem")
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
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
