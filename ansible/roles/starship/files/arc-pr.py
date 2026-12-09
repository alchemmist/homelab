#!/usr/bin/env python3
"""Background Arcanum PR (review-request) number refresher for starship.

The prompt never calls this on the render path. A zsh precmd hook (see ~/.zshrc)
tracks the root/branch in the shell and, when the cache is stale, launches this
detached. The script writes a ready-to-print file that the starship module
simply `cat`s.

  arc-pr.py refresh <root> <branch> <base>
    writes <base>.pr -> "(#14031057)" or empty
"""

import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

USAGE_MINIMUM_ARGS = 5


def arc(args: "Sequence[str]", cwd: str | None = None) -> str:
    """Run one arc operation and return its stdout, or empty text on failure."""
    try:
        return subprocess.run(
            ["arc", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def write_atomic(path: Path, content: str) -> None:
    """Write the content through a temporary file so readers never see a partial write."""
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_text(content)
    tmp.replace(path)


def refresh(root: str, branch: str, base: str) -> None:
    """Refresh the cached PR number for the branch into <base>.pr.

    arc pr status resolves the local branch -> remote ->
    review-request; on a branch without a PR (including trunk) the
    output is plain text, not JSON, and that case lands in the
    except branch below and clears the cache.
    """
    base_path = Path(base + ".pr")
    base_path.parent.mkdir(parents=True, exist_ok=True)
    pr_out = ""
    out = arc(["pr", "status", branch or "", "--json"], cwd=root)
    try:
        payload = json.loads(out)
        num = payload.get("id")
        if num and payload.get("status") not in ("merged", "discarded", "closed"):
            pr_out = f"(#{num})"
    except (ValueError, TypeError):
        pr_out = ""
    write_atomic(base_path, pr_out)


def main() -> None:
    """Dispatch the refresh command line."""
    if len(sys.argv) >= USAGE_MINIMUM_ARGS and sys.argv[1] == "refresh":
        refresh(sys.argv[2], sys.argv[3], sys.argv[4])


if __name__ == "__main__":
    main()
