"""Check read-only regional review output and cross-region key isolation."""

import hashlib
from typing import TYPE_CHECKING

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from tools.private_api_dns.probe_csr import REGIONS
from tools.private_api_dns.probe_journal import submit
from tools.private_api_dns.probe_review import pending_set

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path


@pytest.mark.parametrize("case", ["ok", "reused", "changed", "condition", "approved"])
def test_pending_set(tmp_path: "Path", case: str) -> None:
    """No partial report for a mismatched receipt, nonpending slot or shared key."""
    objects: dict[str, dict[str, object]] = {}

    def create(doc: "Mapping[str, object]") -> dict[str, object]:
        return objects.setdefault(name, {**doc, "metadata": {"name": name, "uid": name + "-uid"}})

    shared = ec.generate_private_key(ec.SECP256R1())
    pins = []
    for region in REGIONS:
        key = shared if case == "reused" else ec.generate_private_key(ec.SECP256R1())
        name = f"socrat-api-readyz-{region}"
        req = (
            x509.CertificateSigningRequestBuilder()
            .subject_name(x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)]))
            .sign(key, hashes.SHA256())
        )
        pins.append(
            hashlib.sha256(
                key.public_key().public_bytes(
                    serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
                )
            ).hexdigest()
        )
        assert (
            submit(
                tmp_path,
                region,
                req.public_bytes(serialization.Encoding.PEM),
                create,
            )
            == "pending-review"
        )
    last = objects["socrat-api-readyz-nl"]
    if case == "changed":
        metadata = last["metadata"]
        assert isinstance(metadata, dict)
        metadata["uid"] = "replacement"
    if case in ("condition", "approved"):
        last["status"] = {
            "conditions": [
                {"type": "Approved", "status": "True" if case == "approved" else "False"}
            ]
        }
    if case == "ok":
        rows = pending_set(tmp_path, objects.__getitem__)
        assert [row["spki_der_sha256"] for row in rows] == pins
        assert all(set(row) == {"name", "uid", "csr_der_sha256", "spki_der_sha256"} for row in rows)
    else:
        with pytest.raises(
            ValueError, match=r"REUSED_REGIONAL_KEY|RECHECK_REGIONAL_STATUS|IDENTITY_DRIFT"
        ):
            pending_set(tmp_path, objects.__getitem__)
