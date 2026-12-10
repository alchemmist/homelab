"""Exercise the filesystem transaction separately from the live mTLS gate."""

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tools.private_api_dns import stage_leaf

if TYPE_CHECKING:
    from collections.abc import Iterable

    from pytest import MonkeyPatch  # noqa: PT013 - annotation-only import


READINESS_FAILED = "READINESS_FAILED"


def digest(data: bytes) -> str:
    """SHA-256 hex digest of one reviewed preimage."""
    return hashlib.sha256(data).hexdigest()


def test_switch_requires_exact_preimage_and_readiness(
    tmp_path: Path, monkeypatch: "MonkeyPatch"
) -> None:
    leaf = tmp_path / "candidate.crt"
    key = tmp_path / "candidate.key"
    active = tmp_path / "readyz-client.pem"
    leaf.write_bytes(b"leaf-A")
    key.write_bytes(b"key-A")
    key.chmod(0o600)
    monkeypatch.setattr(stage_leaf, "check", lambda *_: None)
    a = stage_leaf.stage(tmp_path, "home", "absent", digest(leaf.read_bytes()))
    before = active.read_bytes()
    leaf.write_bytes(b"leaf-B")
    key.write_bytes(b"key-B")
    with pytest.raises(ValueError, match="GENERATION_CHANGED"):
        stage_leaf.stage(tmp_path, "home", "absent", digest(leaf.read_bytes()))
    with pytest.raises(ValueError, match="APPROVED_LEAF_CHANGED"):
        stage_leaf.stage(tmp_path, "home", a, digest(b"other"))

    def fail(*_args: "Iterable[object]") -> None:
        raise ValueError(READINESS_FAILED)

    monkeypatch.setattr(stage_leaf, "check", fail)
    with pytest.raises(ValueError, match="READINESS_FAILED"):
        stage_leaf.stage(tmp_path, "home", a, digest(leaf.read_bytes()))
    assert active.read_bytes() == before
    monkeypatch.setattr(stage_leaf, "check", lambda *_: None)
    b = stage_leaf.stage(tmp_path, "home", a, digest(leaf.read_bytes()))
    assert a != b
    assert digest(active.read_bytes()) == b
    assert (tmp_path / f"previous-{a}.pem").read_bytes() == before
