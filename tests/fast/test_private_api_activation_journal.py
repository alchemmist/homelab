import base64
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from tools.private_api_dns.activation_journal import SLOTS, reconcile
from tools.private_api_dns.probe_journal import submit


def test_restart_after_staging_never_infers_wire_acceptance(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name(
        [x509.NameAttribute(x509.NameOID.COMMON_NAME, "socrat-api-readyz-home")]
    )
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(name)
        .sign(key, hashes.SHA256())
    )
    cur = {}

    def create(req):
        cur.update(req)
        cur["metadata"]["uid"] = "original"
        return cur

    submit(tmp_path, "home", csr.public_bytes(serialization.Encoding.PEM), create)
    t = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(t - timedelta(seconds=5))
        .not_valid_after(t + timedelta(seconds=600))
        .add_extension(
            x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.CLIENT_AUTH]), False
        )
        .sign(key, hashes.SHA256())
    )
    leaf = cert.fingerprint(hashes.SHA256()).hex()
    cur["status"] = {
        "conditions": [{"type": "Approved", "status": "True"}],
        "certificate": base64.b64encode(
            cert.public_bytes(serialization.Encoding.PEM)
        ).decode(),
    }

    def attempt(witness, active=lambda: leaf):
        return reconcile(tmp_path, "home", lambda _: cur, active, witness)

    assert attempt(None, lambda: None) == "issued-not-staged"
    assert attempt(lambda *_: None) == "staged-awaiting-wire-proof"

    def proof(_, digest, nonce):
        return {
            "challenge": nonce,
            "generation": "fixture-process-2",
            "slots": {s: digest for s in SLOTS},
        }

    with pytest.raises(ValueError, match="WIRE_PROOF"):
        attempt(lambda *a: {**proof(*a), "challenge": "stale"})
    with pytest.raises(ValueError, match="STAGED_LEAF_CHANGED"):
        attempt(proof, iter([leaf, "different"]).__next__)
    assert not (tmp_path / "home/accepted.json").exists()
    assert attempt(proof) == "accepted"
    assert attempt(None) == "previously-accepted-not-current-health"
