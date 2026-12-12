"""Restart-after-staging must never infer wire acceptance from disk state alone."""

import base64
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Mapping

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID

from tools.private_api_dns.activation_journal import SLOTS, reconcile
from tools.private_api_dns.probe_journal import submit

Observe = Callable[[str, str, str], "Mapping[str, object] | None"]


def test_restart_after_staging_never_infers_wire_acceptance(tmp_path: Path) -> None:
    """Only a per-generation wire witness accepts a staged leaf; restart alone never does."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "socrat-api-readyz-home")])
    csr = x509.CertificateSigningRequestBuilder().subject_name(name).sign(key, hashes.SHA256())
    cur: dict[str, object] = {}

    def create(req: "Mapping[str, object]") -> dict[str, object]:
        cur.update(req)
        metadata = cast("dict[str, object]", cur["metadata"])
        metadata["uid"] = "original"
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
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    leaf = cert.fingerprint(hashes.SHA256()).hex()
    cur["status"] = {
        "conditions": [{"type": "Approved", "status": "True"}],
        "certificate": base64.b64encode(cert.public_bytes(serialization.Encoding.PEM)).decode(),
    }

    def attempt(
        witness: "Observe | None",
        active: "Callable[[], str]" = lambda: leaf,
    ) -> str:
        return reconcile(tmp_path, "home", lambda _: cur, active, cast("Observe", witness))

    assert attempt(None, cast("Callable[[], str]", lambda: None)) == "issued-not-staged"
    assert attempt(lambda *_args: None) == "staged-awaiting-wire-proof"

    def proof(_site: str, digest: str, nonce: str) -> dict[str, object]:
        return {
            "challenge": nonce,
            "generation": "fixture-process-2",
            "slots": dict.fromkeys(SLOTS, digest),
        }

    with pytest.raises(ValueError, match="WIRE_PROOF"):
        attempt(lambda *args: {**proof(*args), "challenge": "stale"})
    with pytest.raises(ValueError, match="STAGED_LEAF_CHANGED"):
        attempt(proof, iter([leaf, "different"]).__next__)
    assert not (tmp_path / "home/accepted.json").exists()
    assert attempt(proof) == "accepted"
    assert attempt(None) == "previously-accepted-not-current-health"
