"""Remove ignored build output without traversing private or nested worktrees."""

import argparse
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP = {
    ".git",
    ".venv",
    ".quality-tools",
    "node_modules",
    ".pi",
    ".playwright-mcp",
    "vendor",
    "_vendor",
}
CACHES = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
OUTPUT = ("reports", ".quality-graph/tmp")


def candidates() -> list[str]:
    """Find cleanup targets in one walk, pruning dependency and cache trees."""
    paths = list(OUTPUT)
    for directory, dirs, files in os.walk("."):
        if directory != "." and (".git" in dirs or ".git" in files):
            dirs.clear()
            continue
        for name in dirs.copy():
            path = os.path.relpath(os.path.join(directory, name))
            if name in CACHES:
                paths.append(path)
            elif name not in SKIP and path not in (*OUTPUT, ".agents/local"):
                continue
            dirs.remove(name)
        paths.extend(
            os.path.join(directory, f)
            for f in files
            if f == ".DS_Store" or f.endswith((".pyc", ".pyo"))
        )
    return paths


def main() -> None:
    """Let Git remove only ignored, untracked entries at the selected paths."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    os.chdir(ROOT)
    paths = candidates()
    for start in range(0, len(paths), 64):
        subprocess.run(
            [
                "git",
                "--literal-pathspecs",
                "clean",
                "-ndX" if args.dry_run else "-fdX",
                "--",
                *paths[start : start + 64],
            ],
            check=True,
        )


if __name__ == "__main__":
    main()
