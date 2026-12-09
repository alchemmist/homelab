"""Fetch only a fixed-size allowlisted decision from the pinned Moscow SSH server."""

import json
import subprocess
from pathlib import Path
from typing import NoReturn, cast

IPS = {"home": "109.173.40.247", "moscow": "91.189.82.238", "nl": "109.120.141.60"}


def answers(local: "dict[str, str]", owners: "dict[str, str]") -> "dict[str, str]":
    """Return the committed site choices for the requested owner cohort.

    On any fetch failure the pinned decision cache is the fallback; with no
    cache the local answers stand.
    """
    base = Path("/var/lib/public-web-priority")
    cache = base / "sites.json"

    def reject() -> NoReturn:
        message = "Invalid owner or site"
        raise ValueError(message)

    try:
        raw = subprocess.check_output(
            [
                "ssh",
                "-F",
                "/dev/null",
                "-o",
                "BatchMode=yes",
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                f"UserKnownHostsFile={base}/known_hosts",
                "-o",
                "IdentitiesOnly=yes",
                "-o",
                "ConnectTimeout=2",
                "-i",
                str(base / "reader"),
                "-p",
                "2222",
                "alchemmist@10.250.0.40",
                "read",
            ],
            timeout=4,
        )
        sites = cast("dict[str, str]", json.loads(raw))
        if set(sites) != set(owners) or not all(v in IPS for v in sites.values()):
            reject()
        tmp = cache.with_suffix(".tmp")
        tmp.write_bytes(raw)
        tmp.replace(cache)
    except (subprocess.SubprocessError, ValueError, OSError, TypeError):
        if not cache.exists():
            return local
        sites = cast("dict[str, str]", json.loads(cache.read_text()))
    return {name: IPS[sites[name]] for name in owners}
