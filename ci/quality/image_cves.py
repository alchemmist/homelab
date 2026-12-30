"""Scan selected public deployment images without granting registry credentials to PRs."""

import json
import re
from pathlib import Path

import yaml

from ci.quality.common import command

SOURCES = (
    "charts/grafana-mcp/values.yaml",
    "deploy/netbird/values.yaml",
    "deploy/boardgames-dev/values.yaml",
    "charts/boardgames-api/values.yaml",
)
SCAN_BUDGET_SECONDS = 1800


def main() -> int:
    """List HIGH/CRITICAL CVEs and block CRITICAL findings with an available fix."""
    blocked = False
    scanned: set[str] = set()
    for source in SOURCES:
        image = yaml.safe_load(Path(source).read_text())["image"]
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", image["digest"]):
            msg = f"Missing immutable image digest in {source}"
            raise ValueError(msg)
        ref = f"{image['repository']}@{image['digest']}"
        if ref in scanned:
            continue
        scanned.add(ref)
        print(f"Scanning {source}: {ref}", flush=True)
        output = command(
            [
                "trivy",
                "image",
                "--image-src",
                "remote",
                "--platform",
                "linux/amd64",
                "--scanners",
                "vuln",
                "--severity",
                "HIGH,CRITICAL",
                "--format",
                "json",
                "--",
                ref,
            ],
            timeout=SCAN_BUDGET_SECONDS,
        ).stdout
        for result in json.loads(output)["Results"]:
            for vuln in result.get("Vulnerabilities", []):
                fix = vuln.get("FixedVersion")
                print(
                    vuln["Severity"],
                    vuln["VulnerabilityID"],
                    vuln["PkgName"],
                    "fix:",
                    fix or "none",
                )
                blocked |= vuln["Severity"] == "CRITICAL" and bool(fix)
    return int(blocked)


if __name__ == "__main__":
    raise SystemExit(main())
