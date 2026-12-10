import hashlib
import json

import pytest

from tools.private_api_dns import recovery_exit as ex
from tools.private_api_dns import recovery_selection as sel


def test_exit_commits_only_after_attestation_then_startup_resumes(
    tmp_path, monkeypatch
):
    root = tmp_path
    digest = lambda data: hashlib.sha256(data).hexdigest()
    old = b"prior"
    new = b"-----BEGIN CERTIFICATE-----\nbmV3\n-----END CERTIFICATE-----\n"
    pin = root / "recovery-selection.json"
    raw = json.dumps(
        {"region": "home", "selected": digest(old), "rejected": digest(new)}
    ).encode()
    for name, value in [
        ("readyz-client.pem", old),
        ("exit-candidate.pem", new),
        (pin.name, raw),
    ]:
        path = root / name
        path.write_bytes(value)
        path.chmod(0o600)
    monkeypatch.setattr(ex, "check", lambda *_: None)
    monkeypatch.setattr(sel, "check", lambda *_: None)

    def promote(witness):
        return ex.promote(root, "home", digest(raw), digest(new), witness)

    with pytest.raises(ValueError, match="NOT_ATTESTED"):
        promote(lambda *_: None)
    assert pin.read_bytes() == raw and (root / "readyz-client.pem").read_bytes() == old

    def proof(region, path, leaf, nonce):
        return {
            "challenge": nonce,
            "generation": "fixture-successor",
            "slots": {s: leaf for s in ("socrat-0", "socrat-1", "socrat-5")},
        }

    assert promote(proof) == digest(new)
    assert (root / "readyz-client.pem").read_bytes() == old
    assert (
        sel.recover(root, "home") == digest(new)
        and (root / "readyz-client.pem").read_bytes() == new
    )
    with pytest.raises(ValueError, match="PIN_CONFLICT"):
        promote(proof)
