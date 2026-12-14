"""Direct backend TLS preflight only. No client PEM, signing, votes or DNS writes."""

import argparse
import http.client
import json
import socket
import sys
from pathlib import Path

from .shadow import NAME
from .stage_leaf import BACKENDS
from .witness_probe import server_context

MAX_CA_BYTES = 65536


def matches(response: http.client.HTTPResponse, ca: bytes) -> bool:
    """Require exact HTTP framing and bytes; never follow redirects."""
    sizes = response.headers.get_all("Content-Length", [])
    encodings = response.headers.get_all("Transfer-Encoding", [])
    if sizes != [str(len(ca))] or encodings or response.status != http.client.OK:
        return False
    return response.read(len(ca) + 1) == ca


def preflight(root: Path) -> dict[str, bool]:
    """Check every fixed API server with the witness runtime's server trust settings."""
    ca = (root / "cluster-ca.pem").read_bytes()
    if not 0 < len(ca) <= MAX_CA_BYTES:
        msg = "INVALID_CA_SIZE"
        raise ValueError(msg)
    ctx = server_context(root)
    results = dict.fromkeys(BACKENDS, False)
    for ip in BACKENDS:
        try:
            with (
                socket.create_connection((ip, 6443), timeout=4) as raw,
                ctx.wrap_socket(raw, server_hostname=NAME) as tls,
            ):
                tls.sendall(
                    (
                        f"GET /cacerts HTTP/1.1\r\nHost: {NAME}:6443\r\nConnection: close\r\n\r\n"
                    ).encode()
                )
                with http.client.HTTPResponse(tls) as response:
                    response.begin()
                    results[ip] = matches(response, ca)
        except (OSError, http.client.HTTPException):
            continue
    if (root / "cluster-ca.pem").read_bytes() != ca:
        msg = "CA_CHANGED_DURING_PREFLIGHT"
        raise ValueError(msg)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    result = preflight(parser.parse_args().root)
    json.dump({"direct_backend_cacerts_only": result}, sys.stdout)
    sys.stdout.write("\n")
    sys.exit(0 if all(result.values()) else 1)
