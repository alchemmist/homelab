"""Exercise the filesystem transaction separately from the live mTLS gate."""

import hashlib
import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tools.private_api_dns import stage_leaf

if TYPE_CHECKING:
    from collections.abc import Iterable


READINESS_FAILED = "READINESS_FAILED"


def digest(data: bytes) -> str:
    """SHA-256 hex digest of one reviewed preimage."""
    return hashlib.sha256(data).hexdigest()


def test_switch_requires_exact_preimage_and_readiness(
    tmp_path: Path, monkeypatch: "pytest.MonkeyPatch"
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


@pytest.mark.parametrize("installed", [True, False])
def test_preimage_changes_during_wire_check(
    tmp_path: Path, monkeypatch: "pytest.MonkeyPatch", *, installed: bool
) -> None:
    """Do not adopt a concurrent occupant or back it up under an obsolete digest."""
    active = tmp_path / "readyz-client.pem"
    if installed:
        active.write_bytes(b"old")
        active.chmod(0o600)
    (tmp_path / "candidate.crt").write_bytes(b"leaf")
    key = tmp_path / "candidate.key"
    key.write_bytes(b"key")
    key.chmod(0o600)

    def change(*_args: object) -> None:
        active.write_bytes(b"other")
        active.chmod(0o600)

    monkeypatch.setattr(stage_leaf, "check", change)
    with pytest.raises(ValueError, match="ACTIVE_GENERATION_CHANGED"):
        stage_leaf.stage(
            tmp_path, "home", digest(b"old") if installed else "absent", digest(b"leaf")
        )
    assert active.read_bytes() == b"other"
    assert {p.name for p in tmp_path.iterdir()} == {
        "readyz-client.pem",
        "candidate.crt",
        "candidate.key",
    }


def test_first_install_exclusive_at_publication(
    tmp_path: Path, monkeypatch: "pytest.MonkeyPatch"
) -> None:
    """Even a new file after the final digest check must survive."""
    (tmp_path / "candidate.crt").write_bytes(b"leaf")
    key = tmp_path / "candidate.key"
    key.write_bytes(b"key")
    key.chmod(0o600)
    link = os.link

    def race(src: Path, dst: Path) -> None:
        dst.write_bytes(b"other")
        link(src, dst)

    monkeypatch.setattr(os, "link", race)
    monkeypatch.setattr(stage_leaf, "check", lambda *_: None)
    with pytest.raises(FileExistsError):
        stage_leaf.stage(tmp_path, "home", "absent", digest(b"leaf"))
    assert (tmp_path / "readyz-client.pem").read_bytes() == b"other"


def test_expiry_margin_consumed_during_checks(
    tmp_path: Path, monkeypatch: "pytest.MonkeyPatch"
) -> None:
    """The last backend returning ok does not override the certificate lifetime gate."""
    calls: list[str | Path] = []

    def run(args: list[str | Path]) -> bytes:
        if "-subject" in args:
            return b"subject=CN=socrat-api-readyz-home"
        if "-checkend" in args:
            assert args[-1] == "60"
            if calls:
                raise TimeoutError
        if args[0] == "curl":
            calls.append(args[args.index("--resolve") + 1])
            return b"ok\n200"
        return b"public"

    monkeypatch.setattr(stage_leaf, "run", run)
    with pytest.raises(TimeoutError):
        stage_leaf.check(tmp_path / "bundle", tmp_path / "server", tmp_path / "client", "home")
    assert calls == [f"{stage_leaf.NAME}:6443:{ip}" for ip in stage_leaf.BACKENDS]
