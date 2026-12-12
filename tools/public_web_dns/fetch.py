"""Fetch only a fixed-size allowlisted decision from the pinned Moscow SSH server."""

import json
import subprocess
from pathlib import Path
from typing import cast

IPS = {"home": "109.173.40.247", "moscow": "91.189.82.238", "nl": "109.120.141.60"}


def answers(local: "dict[str, str]", owners: "list[str]") -> "dict[str, str]":
    """Return the committed site choices for the requested owner cohort.

    On any fetch failure the pinned decision cache and the last verified
    snapshot are the fallbacks, each re-validated against the reviewed
    allowlist; with no snapshot the local answers stand. When the managed
    Kosm wildcard owner is in the cohort and any snapshot exists, a
    snapshot that fails validation refuses the decision instead of
    silently retaining the existing zone.
    """
    base = Path("/var/lib/public-web-priority")
    cache = base / "sites.json"
    verified = base / "last-verified-sites.json"

    def validate(raw: bytes) -> "dict[str, str]":
        """Keep unknown owners and unknown site values out of the zone."""
        sites = cast("dict[str, str]", json.loads(raw))
        if set(sites) != set(owners) or not all(v in IPS for v in sites.values()):
            message = "Invalid owner or site"
            raise ValueError(message)
        return sites

    def write_snapshot(path: Path, raw: bytes) -> None:
        """Replace a complete verified snapshot atomically."""
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(raw)
        tmp.replace(path)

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
        sites = validate(raw)
        write_snapshot(verified, raw)
        write_snapshot(cache, raw)
    except (subprocess.SubprocessError, ValueError, OSError):
        try:
            sites = validate(cache.read_bytes())
        except (ValueError, OSError):
            sites = None
        if sites is None:
            try:
                sites = validate(verified.read_bytes())
            except (ValueError, OSError):
                sites = None
        if sites is None:
            if "*.apps.socrat" in owners and (cache.exists() or verified.exists()):
                message = "Both managed DNS snapshots are invalid; retaining the existing zone"
                raise ValueError(message) from None
            return local
    decided = cast("dict[str, str]", sites)
    return {name: IPS[decided[name]] for name in owners}
