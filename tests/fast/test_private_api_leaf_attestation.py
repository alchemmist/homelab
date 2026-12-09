"""The attestation fragment accepts only exact public certificate fingerprints."""

import pytest

from tools.private_api_dns.proxy_leaf_attestation import checks


def test_attestation_before_regular_readyz():
    sha = "1a" * 32
    steps = checks(sha).splitlines()
    assert "selfsubjectreviews" in steps[1]
    assert steps[2:4] == [
        "    http-check expect status 201",
        f"    http-check expect string X509SHA256={sha}",
    ]
    assert (
        steps[0]
        == steps[-1]
        == "    http-check connect ssl sni api.socrat.alchemmist.xyz"
    )


@pytest.mark.parametrize("value", ["", "00" * 31, "ff" * 32 + "\n", "." * 64])
def test_invalid_fingerprint(value):
    with pytest.raises(ValueError, match="EXPECTED_DER_SHA256"):
        checks(value)
