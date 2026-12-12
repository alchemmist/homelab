"""Recovery exit commits only after a fresh witness attestation."""

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tools.private_api_dns import recovery_exit as ex
from tools.private_api_dns import recovery_selection as sel

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


def digest(data: bytes) -> str:
    """Hash one pinned blob to its reviewed sha256 digest."""
    return hashlib.sha256(data).hexdigest()


def test_exit_commits_only_after_attestation_then_startup_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only an attested witness proof promotes the exit candidate; recovery then applies it."""
    root = tmp_path
    old = b"prior"
    new = b"-----BEGIN CERTIFICATE-----\nbmV3\n-----END CERTIFICATE-----\n"
    pin = root / "recovery-selection.json"
    raw = json.dumps({"region": "home", "selected": digest(old), "rejected": digest(new)}).encode()
    for name, value in [
        ("readyz-client.pem", old),
        ("exit-candidate.pem", new),
        (pin.name, raw),
    ]:
        path = root / name
        path.write_bytes(value)
        path.chmod(0o600)
    monkeypatch.setattr(ex, "check", lambda *_args: None)
    monkeypatch.setattr(sel, "check", lambda *_args: None)

    def promote(
        observe: "Callable[[str, Path, str, str], Mapping[str, object] | None]",
    ) -> str:
        """Promote through the witness seam with the given observe callable."""
        return ex.promote(root, "home", digest(raw), digest(new), observe)

    with pytest.raises(ValueError, match="NOT_ATTESTED"):
        promote(lambda *_args: None)
    assert pin.read_bytes() == raw
    assert (root / "readyz-client.pem").read_bytes() == old

    def observe(_region: str, _path: Path, leaf: str, nonce: str) -> dict[str, object]:
        return {
            "challenge": nonce,
            "generation": "fixture-successor",
            "slots": dict.fromkeys(("socrat-0", "socrat-1", "socrat-5"), leaf),
        }

    promoted = promote(observe)
    assert isinstance(promoted, str)
    assert promoted == digest(new)
    assert (root / "readyz-client.pem").read_bytes() == old
    assert sel.recover(root, "home") == digest(new)
    assert (root / "readyz-client.pem").read_bytes() == new
    with pytest.raises(ValueError, match="PIN_CONFLICT"):
        promote(observe)
