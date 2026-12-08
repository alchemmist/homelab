"""Fetch only a fixed-size allowlisted decision from the pinned Moscow SSH server."""

import json
import subprocess
from pathlib import Path


def answers(local, owners):
    base = Path("/var/lib/public-web-priority")
    cache = base / "sites.json"
    ips = {"home": "109.173.40.247", "moscow": "91.189.82.238", "nl": "109.120.141.60"}
    verified = base / "last-verified-sites.json"

    def validate(raw):
        """Keep unknown owners and unknown site values out of the zone."""
        data = json.loads(raw)
        if (
            not isinstance(data, dict)
            or set(data) != set(owners)
            or not all(isinstance(v, str) and v in ips for v in data.values())
        ):
            raise ValueError("Invalid owner or site")
        return data

    def write_snapshot(path, raw):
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
        for snapshot in (cache, verified):
            try:
                sites = validate(snapshot.read_bytes())
                break
            except (ValueError, OSError):
                continue
        else:
            if "*.apps.socrat" in owners and (cache.exists() or verified.exists()):
                raise ValueError("Both managed DNS snapshots are invalid; retaining the existing zone") from None
            return local
    return {name: ips[sites[name]] for name in owners}
