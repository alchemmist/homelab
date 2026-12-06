#!/usr/bin/env python3
"""Background refresher for the starship GitHub PR module.

The prompt NEVER calls this on the render path. A zsh precmd hook (see ~/.zshrc)
computes repo/branch in-shell and, when the cache is stale, spawns this detached.
It writes a ready-to-print file the starship module just `cat`s.

  gh-prompt.py refresh <root> <branch> <base>
    writes <base>.pr -> "(#123)" or empty
"""

import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

REFRESH_ARGC = 5


def gh(args: Sequence[str], cwd: str | None = None) -> str:
    """Run one read-only gh query and return its stdout, or "" when it fails."""
    try:
        return subprocess.run(
            ["gh", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def write_atomic(path: str, content: str) -> None:
    """Write content to a temp sibling and rename it over the target."""
    tmp = Path(f"{path}.tmp.{os.getpid()}")
    with tmp.open("w") as handle:
        handle.write(content)
    tmp.replace(Path(path))


def refresh(root: str, branch: str, base: str) -> None:
    """Refresh the cached PR suffix file for the checked-out branch."""
    Path(base).parent.mkdir(parents=True, exist_ok=True)
    pr_out = ""
    if root:
        repo = gh(
            ["repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
            cwd=root,
        )
        if repo:
            pr = gh(
                ["pr", "view", branch or "", "--json", "number", "-q", ".number"],
                cwd=root,
            )
            if pr:
                pr_out = f"(#{pr})"
    write_atomic(base + ".pr", pr_out)


def main() -> None:
    """Dispatch the detached refresh request from the zsh precmd hook."""
    if len(sys.argv) >= REFRESH_ARGC and sys.argv[1] == "refresh":
        refresh(sys.argv[2], sys.argv[3], sys.argv[4])


if __name__ == "__main__":
    main()
