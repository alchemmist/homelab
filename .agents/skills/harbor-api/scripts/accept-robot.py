"""Install a project robot secret from stdin without logging it."""

import json
import os
import re
import sys
import tempfile
from pathlib import Path


def main(project: str) -> None:
    """Install one reviewed robot secret into the private per-project config."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", project):
        message = "Invalid project"
        raise SystemExit(message)
    secret = sys.stdin.buffer.read(513).rstrip(b"\r\n")
    if not re.fullmatch(rb"[!-~]{1,510}", secret):
        message = "Expected one robot secret"
        raise SystemExit(message)
    os.umask(0o077)
    directory = Path.home() / ".config/homelab/harbor" / project
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as out:
        json.dump({"name": f"robot${project}+agent", "secret": secret.decode()}, out)
    Path(out.name).replace(directory / "agent.json")


if __name__ == "__main__":
    main(sys.argv[1])
