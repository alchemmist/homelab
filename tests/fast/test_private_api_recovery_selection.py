"""Pinned recovery selections stay pinned until the reviewed restore completes."""

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tools.private_api_dns import recovery_selection as recovery
from tools.private_api_dns.stage_leaf import stage

if TYPE_CHECKING:
    from collections.abc import Iterable

    from pytest import MonkeyPatch  # noqa: PT013 - annotation-only import

EXPIRED = "expired"


def digest(data: bytes) -> str:
    """SHA-256 hex digest of one reviewed preimage."""
    return hashlib.sha256(data).hexdigest()


def test_restart_after_pin_before_restore(tmp_path: Path, monkeypatch: "MonkeyPatch") -> None:
    """A pinned selection refuses restarts until the restore replays exactly."""
    root = tmp_path
    active = root / "readyz-client.pem"
    rejected, selected = (digest(b"new"), digest(b"old"))
    prior = root / f"previous-{selected}.pem"
    for p, data in [(active, b"new"), (prior, b"old")]:
        p.write_bytes(data)
        p.chmod(0o600)

    def fail(*_args: "Iterable[object]") -> None:
        raise ValueError(EXPIRED)

    monkeypatch.setattr(recovery, "check", fail)
    with pytest.raises(ValueError, match="expired"):
        recovery.recover(root, "home", (rejected, selected))
    assert active.read_bytes() == b"new"
    with pytest.raises(ValueError, match="PINNED"):
        stage(root, "home", rejected, "ignored")
    monkeypatch.setattr(recovery, "check", lambda *_: None)
    prior.write_bytes(b"unknown")
    with pytest.raises(ValueError, match="PREIMAGE_CHANGED"):
        recovery.recover(root, "home")
    prior.write_bytes(b"old")
    assert recovery.recover(root, "home") == selected
    assert recovery.recover(root, "home") == selected
    assert active.read_bytes() == b"old"
