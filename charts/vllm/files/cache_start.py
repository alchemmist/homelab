"""Select the pinned local inference snapshot before starting the native CLI."""

import hashlib
import os
import sys
from pathlib import Path

MODEL = "RedHatAI/Qwen3.8-27B-INT4"
REVISION = "91bd022d5b49442a868bc35008f6c21e1860edfa"
PREFIX = [MODEL, "--revision", REVISION, "--tokenizer-revision", REVISION]
FILES = {
    "chat_template.jinja": (8952, "c0c686f9c38d70d179fb7b5f5aa7530bc913dda3"),
    "config.json": (20952, "c16a4740ae6ad1f4d335f679ceb2a93f33c7256c"),
    "generation_config.json": (214, "1f489fac1c66a575e119c65483a27147f0aab231"),
    "model.safetensors": (
        18603387656,
        "fd5c287e3a03f30b0e53fd5fe66ec90ab5fdd94807f7f8df699cca3ae9534910",
    ),
    "model.safetensors.index.json": (170752, "b4a12b678f3099fa2bfa26c3745ff25482806f7d"),
    "model_mtp.safetensors": (
        849400392,
        "1d8268aa85ace093a561e3e7b63b9d390dac1cd55a90cd55b5ec509c3c9da9fe",
    ),
    "processor_config.json": (1220, "43c4343ec493f200e452f87a7c6649ecdfcce1ac"),
    "tokenizer.json": (
        19989325,
        "06b9509352d2af50381ab2247e083b80d32d5c0aba91c272ca9ff729b6a0e523",
    ),
    "tokenizer_config.json": (1166, "b4acebe045132228e18a4e2ca7f75ce137d1fbf7"),
}


def matches_blob(path: Path, repo: Path, blob: str) -> bool:
    """Permit a deduplicated tokenizer only with the pinned SHA-256."""
    expected = repo / "blobs" / blob
    if path.readlink() != Path("../../blobs") / blob:
        return False
    resolved = path.resolve(strict=True)
    if resolved == expected:
        return True
    if path.name != "tokenizer.json" or not resolved.is_relative_to(repo.parent / "blobs"):
        return False
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest() == blob


def cached_model(home: Path, args: list[str]) -> Path | None:
    """Check snapshot membership, blob targets and sizes without reading 19 GB of weights."""
    if not home.is_absolute() or args[: len(PREFIX)] != PREFIX:
        return None
    repo = home / "hub" / ("models--" + MODEL.replace("/", "--"))
    snapshot = repo / "snapshots" / REVISION
    try:
        if {path.name for path in snapshot.iterdir()} != FILES.keys():
            return None
        for name, (size, blob) in FILES.items():
            path = snapshot / name
            if (
                not path.is_file()
                or path.stat().st_size != size
                or not os.access(path, os.R_OK)
                or not matches_blob(path, repo, blob)
            ):
                return None
    except (OSError, RuntimeError):
        return None
    return snapshot


if __name__ == "__main__":
    snapshot = cached_model(Path(os.environ.get("HF_HOME", "")), sys.argv[1:])
    if snapshot is not None:
        print(snapshot)
