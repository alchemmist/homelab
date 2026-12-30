"""Apply the pinned Muse INT4 backport in a private writable import tree."""

import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import TypedDict


class SourcePatch(TypedDict):
    """Line replacements pinned to the original and resulting source digests."""

    original: str
    result: str
    changes: list[tuple[int, int, list[str]]]


def patch(source: bytes, entry: SourcePatch) -> bytes:
    """Reject any source or result that differs from the tested image."""
    if hashlib.sha256(source).hexdigest() != entry["original"]:
        raise RuntimeError("Unexpected vLLM source; check the pinned image")
    lines = source.decode().splitlines(keepends=True)
    for first, last, replacement in reversed(entry["changes"]):
        lines[first:last] = replacement
    result = "".join(lines).encode()
    if hashlib.sha256(result).hexdigest() != entry["result"]:
        raise RuntimeError("Muse overlay checksum mismatch")
    return result


def main() -> None:
    """Keep the image untouched and share patched imports with spawned workers."""
    base = next(Path(d) for d in sys.path if (Path(d) / "vllm/model_executor").is_dir())
    root = Path(tempfile.mkdtemp(prefix="muse-"))
    shutil.copytree(
        base / "vllm",
        root / "vllm",
        symlinks=True,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        copy_function=lambda src, dst: os.symlink(src, dst),
    )
    for name, entry in json.loads(Path("/runtime/muse-offsets.json").read_text()).items():
        target = root / name
        if not target.is_symlink() or not target.parent.resolve().is_relative_to(root / "vllm"):
            raise RuntimeError("Invalid overlay target")
        result = patch(target.read_bytes(), entry)
        target.unlink()
        target.write_bytes(result)
    os.chdir(root)
    os.environ["PYTHONPATH"] = str(root) + os.pathsep + os.environ.get("PYTHONPATH", "")
    os.execv(
        sys.executable,
        [sys.executable, "-m", "vllm.entrypoints.openai.api_server", *sys.argv[1:]],
    )


if __name__ == "__main__":
    main()
