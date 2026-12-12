"""Crash boundaries for the operator-owned regional renewal journal."""

from copy import deepcopy
from typing import TYPE_CHECKING

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from tools.private_api_dns.probe_journal import resume, submit

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path


def request() -> bytes:
    cn = x509.NameAttribute(x509.NameOID.COMMON_NAME, "socrat-api-readyz-home")
    return (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([cn]))
        .sign(ec.generate_private_key(ec.SECP256R1()), hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )


@pytest.mark.parametrize("lost", [True, False])
def test_restart_does_not_create_twice(tmp_path: "Path", *, lost: bool) -> None:
    """Losing the create outcome requires review before any adopts or repeats."""
    slot: dict[str, object] = {}

    def create(req: "Mapping[str, object]") -> "Mapping[str, object]":
        slot.update(deepcopy(req))
        metadata = slot["metadata"]
        assert isinstance(metadata, dict)
        metadata["uid"] = "original"
        if lost:
            raise TimeoutError
        return slot

    pem = request()
    if lost:
        with pytest.raises(TimeoutError):
            submit(tmp_path, "home", pem, create)
        with pytest.raises(ValueError, match="OUTCOME_UNKNOWN"):
            resume(tmp_path, "home", lambda _: pytest.fail("adopted without receipt"))
    else:
        assert submit(tmp_path, "home", pem, create) == "pending-review"
        assert resume(tmp_path, "home", lambda _: slot) == "pending-review"
        replacement_metadata = slot["metadata"]
        assert isinstance(replacement_metadata, dict)
        replacement_metadata["uid"] = "replacement"
        with pytest.raises(ValueError, match="IDENTITY_DRIFT"):
            resume(tmp_path, "home", lambda _: slot)
    with pytest.raises(FileExistsError):
        submit(tmp_path, "home", request(), lambda _: pytest.fail("second create"))
