"""Exercise the stopped tree stream without contacting either production PVC."""

import io
import os
from pathlib import Path

import pytest

from scripts.thanos_migration import cold_tree as tree


def admit() -> bool:
    """Keep the synthetic fixture independent of production admission."""
    return True


@pytest.fixture
def source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    if not hasattr(os, "listxattr"):
        monkeypatch.setattr(os, "listxattr", lambda *args, **kwargs: [], raising=False)
    root = tmp_path / "source"
    root.mkdir()
    (root / ".rustfs.sys").mkdir()
    (root / ".rustfs.sys" / "state").write_bytes(b"")
    (root / "thanos-workshop").mkdir()
    (root / "thanos-workshop" / "chunk").write_bytes(b"abcd" * tree.CHUNK)
    (root / "empty").mkdir()
    for path in [root, *root.rglob("*")]:
        path.chmod(0o755 if path.is_dir() else 0o644)
    return root


def test_exact_tree(source: Path, tmp_path: Path) -> None:
    stream = io.BytesIO()
    expected = tree.digest(source, admit, stream)
    stream.seek(0)
    target = tmp_path / "target"
    assert tree.receive(target, stream, admit) == expected
    assert tree.inspect(source, admit) == tree.inspect(target, admit)
    assert tree.digest(source, admit) == tree.digest(target, admit)
    with pytest.raises(FileExistsError):
        tree.receive(target, stream, admit)


@pytest.mark.parametrize(
    "bad", ["../escape", "/absolute", "a/../b", "a//b", "./b", "a/", "a\x00b", ""]
)
def test_bad_name(bad: str) -> None:
    with pytest.raises(ValueError):
        tree.Entry.parse(tree.Entry(bad, 0, 1).encode())


@pytest.mark.parametrize("failure", ["truncated", "mutation", "trailing", "metadata"])
def test_corruption(source: Path, tmp_path: Path, failure: str) -> None:
    stream = io.BytesIO()
    tree.digest(source, admit, stream)
    data = stream.getvalue()
    corrupt = {
        "truncated": data[:-128],
        "mutation": data.replace(b"abcd", b"dcba", 1),
        "trailing": data + b"x",
        "metadata": data.replace(b"empty", b"other", 1),
    }
    with pytest.raises(ValueError):
        tree.receive(tmp_path / "target", io.BytesIO(corrupt[failure]), admit)


@pytest.mark.parametrize("kind", ["mode", "hardlink", "link", "xattr"])
def test_reject_unsupported(source: Path, kind: str, monkeypatch: pytest.MonkeyPatch) -> None:
    item = source / ".rustfs.sys" / "state"
    if kind == "hardlink":
        (source / "alias").hardlink_to(item)
    if kind == "link":
        (source / "alias").symlink_to(item)
    if kind == "mode":
        item.chmod(0o600)
    if kind == "xattr":
        monkeypatch.setattr(os, "listxattr", lambda *args, **kwargs: ["user.test"])
    with pytest.raises(ValueError):
        tree.digest(source, admit)


def test_revocation_leaves_partial_unaccepted(source: Path, tmp_path: Path) -> None:
    stream = io.BytesIO()
    tree.digest(source, admit, stream)
    stream.seek(0)

    def guard() -> bool:
        if stream.tell() > tree.CHUNK:
            raise TimeoutError
        return True

    with pytest.raises(TimeoutError):
        tree.receive(tmp_path / "target", stream, guard)
    assert stream.tell() < 2 * tree.CHUNK
    assert tree.digest(source, admit)


def test_negative_guard_cannot_be_ignored(source: Path) -> None:
    with pytest.raises(ValueError):
        tree.digest(source, lambda: False)


def test_metadata_change_before_trailer(source: Path) -> None:
    stream = io.BytesIO()

    def guard() -> bool:
        if stream.tell() > tree.CHUNK:
            (source / "new").touch()
        return True

    with pytest.raises(ValueError):
        tree.digest(source, guard, stream)


def test_foreign_security_label_fails_readback(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stream = io.BytesIO()
    with monkeypatch.context() as patch:
        patch.setattr(os, "listxattr", lambda *args, **kwargs: ["security.selinux"])
        patch.setattr(os, "getxattr", lambda *args, **kwargs: b"foreign", raising=False)
        tree.digest(source, admit, stream)
    stream.seek(0)
    with pytest.raises(ValueError):
        tree.receive(tmp_path / "target", stream, admit)
