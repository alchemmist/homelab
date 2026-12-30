"""Reclaim inactive test fixtures left by a running mutation stage."""

import os
import re
import stat
import time
from pathlib import Path


def busy_dirs(root: Path) -> set[str]:
    """Protect open files and process working directories."""
    busy = set()
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            for link in [proc / "cwd", *(proc / "fd").iterdir()]:
                try:
                    target = link.readlink()
                except OSError:
                    continue
                if target.is_relative_to(root) and target != root:
                    busy.add(target.relative_to(root).parts[0])
        except OSError:
            continue
    return busy


def sweep(root: Path) -> None:
    """Only remove closed, unchanged, single-link test DB fixtures older than one hour."""
    cutoff = time.time() - 3600
    busy = busy_dirs(root)
    count = size = 0
    for name in os.listdir(root):
        if name in busy or not re.fullmatch(r"tmp[a-z0-9_]{8}", name):
            continue
        path = root / name
        try:
            fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
        except (FileNotFoundError, NotADirectoryError):
            continue
        try:
            directory = os.fstat(fd)
            if directory.st_uid != os.getuid() or directory.st_mtime > cutoff:
                continue
            names = set(os.listdir(fd))
            if (
                not {"test.db", ".auth_secret"}
                <= names
                <= {"test.db", ".auth_secret", ".encryption_key"}
            ):
                continue
            files = [os.stat(f, dir_fd=fd, follow_symlinks=False) for f in names]
            if any(
                not stat.S_ISREG(s.st_mode)
                or s.st_nlink != 1
                or s.st_uid != os.getuid()
                or s.st_mtime > cutoff
                for s in files
            ):
                continue
            if os.fstat(fd).st_mtime_ns != directory.st_mtime_ns:
                continue
            for f in names:
                os.unlink(f, dir_fd=fd)
            path.rmdir()
            count += 1
            size += sum(s.st_blocks * 512 for s in files)
        finally:
            os.close(fd)
    print(f"fixtures={count} bytes={size}", flush=True)


if __name__ == "__main__":
    sweep(Path.home() / "mutation-851/sandbox")
