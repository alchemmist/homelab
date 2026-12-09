"""Inspect an operator-created regional CSR slot; no API writes, approval or installation."""

import argparse
import base64
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import ExtendedKeyUsageOID

from tools.private_api_dns.probe_csr import REGIONS, manifest


def inspect(region: str, pem: bytes, stored: dict, uid: str) -> str:
    """Bind readback to the creation receipt and exact request, failing on conflicts."""
    expected = manifest(region, pem)
    meta = stored.get("metadata", {})
    if (
        not uid
        or meta.get("uid") != uid
        or meta.get("name") != expected["metadata"]["name"]
        or meta.get("deletionTimestamp")
    ):
        raise ValueError("CSR_SLOT_IDENTITY_DRIFT")
    if any(stored.get("spec", {}).get(k) != v for k, v in expected["spec"].items()):
        raise ValueError("CSR_SLOT_REQUEST_CONFLICT")
    status = stored.get("status", {})
    conditions = {
        c["type"] for c in status.get("conditions", []) if c.get("status") == "True"
    }
    if conditions - {"Approved"}:
        raise ValueError("CSR_SLOT_FAILED_OR_DENIED")
    if not status.get("certificate"):
        return "approved-awaiting-signer" if conditions else "pending-review"
    if "Approved" not in conditions:
        raise ValueError("UNEXPECTED_CERTIFICATE")
    cert = x509.load_pem_x509_certificate(
        base64.b64decode(status["certificate"], validate=True)
    )
    req = x509.load_pem_x509_csr(pem)
    if (
        cert.subject != req.subject
        or cert.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        != req.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        or set(cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value)
        != {ExtendedKeyUsageOID.CLIENT_AUTH}
    ):
        raise ValueError("ISSUED_IDENTITY_MISMATCH")
    return "issued-needs-chain-expiry-and-wire-verification"


def expiry_metric(region: str, public_leaf: bytes) -> str:
    """Report file expiry, not chain validity or the leaf currently loaded by HAProxy."""
    if region not in REGIONS or b"PRIVATE KEY" in public_leaf:
        raise ValueError("EXPECTED_PUBLIC_REGIONAL_LEAF")
    cert = x509.load_pem_x509_certificate(public_leaf)
    if cert.subject != x509.Name(
        [x509.NameAttribute(x509.NameOID.COMMON_NAME, f"socrat-api-readyz-{region}")]
    ):
        raise ValueError("UNEXPECTED_LEAF_SUBJECT")
    return f'socrat_private_api_probe_file_not_after_seconds{{region="{region}"}} {int(cert.not_valid_after_utc.timestamp())}'


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("region", choices=REGIONS)
    parser.add_argument("public_leaf", type=Path)
    args = parser.parse_args()
    print(expiry_metric(args.region, args.public_leaf.read_bytes()))
