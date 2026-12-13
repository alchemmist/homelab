"""Inspect an operator-created regional CSR slot; no API writes, approval or installation."""

import argparse
import base64
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Mapping

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import ExtendedKeyUsageOID

from tools.private_api_dns.probe_csr import REGIONS, manifest


def inspect(region: str, pem: bytes, stored: "Mapping[str, object]", uid: str) -> str:
    """Bind readback to the creation receipt and exact request, failing on conflicts."""
    expected = manifest(region, pem)
    meta = cast("Mapping[str, object]", stored.get("metadata", {}))
    name = cast("str", cast("Mapping[str, object]", expected["metadata"])["name"])
    if (
        not uid
        or meta.get("uid") != uid
        or meta.get("name") != name
        or meta.get("deletionTimestamp")
    ):
        msg = "CSR_SLOT_IDENTITY_DRIFT"
        raise ValueError(msg)
    spec = cast("Mapping[str, object]", expected["spec"])
    if any(
        cast("Mapping[str, object]", stored.get("spec", {})).get(k) != v for k, v in spec.items()
    ):
        msg = "CSR_SLOT_REQUEST_CONFLICT"
        raise ValueError(msg)
    status = cast("Mapping[str, object]", stored.get("status", {}))
    raw_conditions = cast("list[Mapping[str, object]]", status.get("conditions", []))
    conditions = {c["type"] for c in raw_conditions if c.get("status") == "True"}
    if conditions - {"Approved"}:
        msg = "CSR_SLOT_FAILED_OR_DENIED"
        raise ValueError(msg)
    if not status.get("certificate"):
        return "approved-awaiting-signer" if conditions else "pending-review"
    if "Approved" not in conditions:
        msg = "UNEXPECTED_CERTIFICATE"
        raise ValueError(msg)
    cert = x509.load_pem_x509_certificate(
        base64.b64decode(cast("str", status["certificate"]), validate=True)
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
        msg = "ISSUED_IDENTITY_MISMATCH"
        raise ValueError(msg)
    return "issued-needs-chain-expiry-and-wire-verification"


def expiry_metric(region: str, public_leaf: bytes) -> str:
    """Report file expiry, not chain validity or the leaf currently loaded by HAProxy."""
    if region not in REGIONS or b"PRIVATE KEY" in public_leaf:
        msg = "EXPECTED_PUBLIC_REGIONAL_LEAF"
        raise ValueError(msg)
    cert = x509.load_pem_x509_certificate(public_leaf)
    if cert.subject != x509.Name(
        [x509.NameAttribute(x509.NameOID.COMMON_NAME, f"socrat-api-readyz-{region}")]
    ):
        msg = "UNEXPECTED_LEAF_SUBJECT"
        raise ValueError(msg)
    return (
        f'socrat_private_api_probe_file_not_after_seconds{{region="{region}"}} '
        f"{int(cert.not_valid_after_utc.timestamp())}"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("region", choices=REGIONS)
    parser.add_argument("public_leaf", type=Path)
    args = parser.parse_args()
    sys.stdout.write(expiry_metric(args.region, args.public_leaf.read_bytes()) + "\n")
