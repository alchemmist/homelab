#!/usr/bin/env python3
"""Credential command for the MCP client's private pipe. Never run to display tokens."""

import argparse
import os
import stat
from pathlib import Path

FILES = {
    "grafana": ".config/homelab/mcp/grafana-client-token",
    "argocd": ".pi/agent/argocd-mcp-token",
    "n8n": ".config/n8n/mcp-token",
    "umami": ".config/homelab/mcp/umami-api-key",
    "grafana-viewer": ".config/homelab/mcp/grafana-viewer-token",
}
CRED_MAX_BYTES = 16384


def read_private(path: Path) -> str:
    """Read a current-user-owned mode-0600 secret file without symlink races.

    O_NOFOLLOW plus fstat avoids a symlink or permission race for
    the secret file.
    """
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd) as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            msg = "Credential must be a current-user-owned regular file with mode 0600"
            raise ValueError(msg)
        value = stream.read(CRED_MAX_BYTES + 1).strip()
    if not value or len(value) > CRED_MAX_BYTES or "\n" in value or "\r" in value:
        msg = "Invalid credential file format"
        raise ValueError(msg)
    return value


def main() -> None:
    """Print the selected MCP credential from the user's private config."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("name", choices=FILES)
    p.add_argument("--raw", action="store_true")
    args = p.parse_args()
    try:
        value = read_private(Path.home() / FILES[args.name])
    except (OSError, ValueError):
        p.exit(1, "MCP credential unavailable or unsafe; follow docs/official-mcp.md.\n")
    print(value if args.raw else "Bearer " + value)


if __name__ == "__main__":
    main()
