"""Prepare one narrowly scoped regional readiness CSR; never grant approval."""

import argparse
import base64
import json
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

REGIONS = ("home", "moscow", "nl")
MAX_PEM_BYTES = 4096


def manifest(region: str, pem: bytes) -> "dict[str, object]":
    """Accept only a signed P-256 request with the regional CN and no extensions."""
    if region not in REGIONS or len(pem) > MAX_PEM_BYTES:
        msg = "Invalid region or request size"
        raise ValueError(msg)
    req = x509.load_pem_x509_csr(pem)
    cn = f"socrat-api-readyz-{region}"
    pub = req.public_key()
    if not (
        req.is_signature_valid
        and req.subject == x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
        and not req.extensions
        and isinstance(pub, ec.EllipticCurvePublicKey)
        and isinstance(pub.curve, ec.SECP256R1)
        and isinstance(req.signature_hash_algorithm, hashes.SHA256)
    ):
        msg = "Unexpected readiness CSR identity, key or extensions"
        raise ValueError(msg)
    return {
        "apiVersion": "certificates.k8s.io/v1",
        "kind": "CertificateSigningRequest",
        "metadata": {"name": cn},
        "spec": {
            "request": base64.b64encode(req.public_bytes(serialization.Encoding.PEM)).decode(),
            "signerName": "kubernetes.io/kube-apiserver-client",
            "expirationSeconds": 600,
            "usages": ["client auth"],
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("region", choices=REGIONS)
    sys.stdout.write(json.dumps(manifest(parser.parse_args().region, sys.stdin.buffer.read(4097))) + "\n")
