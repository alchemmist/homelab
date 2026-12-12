"""Exercise the identity boundary before regional readiness CSR creation."""

import base64
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from tools.private_api_dns.probe_csr import manifest
from tools.private_api_dns.probe_slot import expiry_metric, inspect

EXPIRATION_SECONDS = 600


@pytest.mark.parametrize(
    "case",
    [
        "valid",
        "other-region",
        "group",
        "san",
        "wrong-curve",
    ],
)
def test_only_known_client_identity(case: str) -> None:
    """Reject other subjects, group claims, alternate names and unexpected keys."""
    cn = "socrat-api-readyz-" + ("nl" if case == "other-region" else "home")
    attrs = [x509.NameAttribute(NameOID.COMMON_NAME, cn)]
    if case == "group":
        attrs.append(x509.NameAttribute(NameOID.ORGANIZATION_NAME, "unexpected"))
    req = x509.CertificateSigningRequestBuilder().subject_name(x509.Name(attrs))
    if case == "san":
        req = req.add_extension(
            x509.SubjectAlternativeName([x509.DNSName("example.invalid")]), critical=False
        )
    key = ec.generate_private_key(ec.SECP384R1() if case == "wrong-curve" else ec.SECP256R1())
    pem = req.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)
    if case == "valid":
        spec = cast("dict[str, object]", manifest("home", pem)["spec"])
        assert spec["expirationSeconds"] == EXPIRATION_SECONDS
        assert spec["usages"] == ["client auth"]
        assert spec["signerName"] == "kubernetes.io/kube-apiserver-client"
    else:
        with pytest.raises(ValueError, match=r"identity, key or extensions|size"):
            manifest("home", pem)


def test_slot_collision_and_public_leaf_metric() -> None:
    """Conflicts stop rather than replacing an in-flight request or approving it."""
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "socrat-api-readyz-home")])
    request = x509.CertificateSigningRequestBuilder().subject_name(subject)
    key = ec.generate_private_key(ec.SECP256R1())
    pem = request.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)
    other = request.sign(ec.generate_private_key(ec.SECP256R1()), hashes.SHA256()).public_bytes(
        serialization.Encoding.PEM
    )
    slot = manifest("home", pem)
    assert slot["metadata"] == manifest("home", other)["metadata"]
    metadata = cast("dict[str, object]", slot["metadata"])
    metadata["uid"] = "receipt"
    assert inspect("home", pem, slot, "receipt") == "pending-review"
    with pytest.raises(ValueError, match="REQUEST_CONFLICT"):
        inspect("home", other, slot, "receipt")
    with pytest.raises(ValueError, match="IDENTITY_DRIFT"):
        inspect("home", pem, slot, "another")
    status: dict[str, object] = {"conditions": [{"type": "Denied", "status": "True"}]}
    slot["status"] = status
    with pytest.raises(ValueError, match="FAILED_OR_DENIED"):
        inspect("home", pem, slot, "receipt")
    now = datetime.now(UTC)
    end = now + timedelta(minutes=10)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(end)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
    )
    cert = builder.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)
    assert expiry_metric("home", cert).endswith(f" {int(end.timestamp())}")
    with pytest.raises(ValueError, match="SUBJECT"):
        expiry_metric("moscow", cert)
    status = {"conditions": [{"type": "Approved", "status": "True"}]}
    slot["status"] = status
    assert inspect("home", pem, slot, "receipt") == "approved-awaiting-signer"
    status["certificate"] = base64.b64encode(cert).decode()
    assert (
        inspect("home", pem, slot, "receipt") == "issued-needs-chain-expiry-and-wire-verification"
    )
    unrelated = ec.generate_private_key(ec.SECP256R1())
    replacement = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(unrelated.public_key())
        .serial_number(2)
        .not_valid_before(now)
        .not_valid_after(end)
        .sign(unrelated, hashes.SHA256())
    )
    status["certificate"] = base64.b64encode(
        replacement.public_bytes(serialization.Encoding.PEM)
    ).decode()
    with pytest.raises(ValueError, match="ISSUED_IDENTITY_MISMATCH"):
        inspect("home", pem, slot, "receipt")
