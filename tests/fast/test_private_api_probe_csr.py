"""Exercise the identity boundary before regional readiness CSR creation."""

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from tools.private_api_dns.probe_csr import manifest


@pytest.mark.parametrize(
    "case", ["valid", "other-region", "group", "san", "wrong-curve"]
)
def test_only_known_client_identity(case):
    """Reject other subjects, group claims, alternate names and unexpected keys."""
    cn = "socrat-api-readyz-" + ("nl" if case == "other-region" else "home")
    attrs = [x509.NameAttribute(NameOID.COMMON_NAME, cn)]
    if case == "group":
        attrs.append(x509.NameAttribute(NameOID.ORGANIZATION_NAME, "unexpected"))
    req = x509.CertificateSigningRequestBuilder().subject_name(x509.Name(attrs))
    if case == "san":
        req = req.add_extension(
            x509.SubjectAlternativeName([x509.DNSName("example.invalid")]), False
        )
    key = ec.generate_private_key(
        ec.SECP384R1() if case == "wrong-curve" else ec.SECP256R1()
    )
    pem = req.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)
    if case == "valid":
        spec = manifest("home", pem)["spec"]
        assert spec["expirationSeconds"] == 600
        assert spec["usages"] == ["client auth"]
        assert spec["signerName"] == "kubernetes.io/kube-apiserver-client"
    else:
        with pytest.raises(ValueError):
            manifest("home", pem)
