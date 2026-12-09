"""Credential-free production witness commands, independent of trigger transport."""

import argparse
import ipaddress
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

MODULES = {
    "tls": "public_tls_wire",
    "resolver-tls": "public_system_tls",
    "dns": "public_dns_snapshot",
    "issued": "issued_entrance_wire",
    "browser": "syncthing_browser_wire",
    "renewal": "entrance_renewal_wire",
}
SITES = {"home", "nl", "moscow"}


def command(operation: str, env: "Mapping[str, str | None]") -> "list[str]":
    """Resolve an allowlisted command without interpolating any shell input."""
    if operation == "survivor":
        site = env.get("SURVIVOR")
        if site not in SITES:
            isolated = "Expected one isolated survivor per job"
            raise ValueError(isolated)
        return ["bash", "ci/quality/runner_entrance_loss.sh", site]
    if operation not in MODULES:
        witness = f"Not a subprocess witness: {operation}"
        raise ValueError(witness)
    if operation == "issued" and env.get("SITE") not in SITES:
        leaf = "Expected an issued-leaf site"
        raise ValueError(leaf)
    args = [sys.executable, "-m", "ci.quality." + MODULES[operation]]
    if operation == "renewal":
        change = env.get("REQUIRE_CHANGE")
        if change not in {"true", "false"}:
            explicit = "Explicit renewal mode required"
            raise ValueError(explicit)
        if env.get("GITHUB_EVENT_NAME") == "schedule" and change != "true":
            scheduled = "Scheduled renewal requires a changed leaf"
            raise ValueError(scheduled)
        if change == "true":
            args.append("--require-change")
    return args


def main() -> int:
    """Dispatch one hosted-runner witness operation."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=[*MODULES, "observer", "survivor"])
    op = parser.parse_args().operation
    if (
        os.environ.get("GITHUB_REF") != "refs/heads/main"
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
    ):
        hosted = "Production witnesses require a hosted default-branch run"
        raise SystemExit(hosted)
    if op == "observer":
        raw = subprocess.check_output(
            ["curl", "-q", "--proto", "=https", "-4fsS", "--max-time", "6", "https://api.ipify.org"]
        )
        ip = ipaddress.IPv4Address(raw.decode("ascii").strip())
        if not ip.is_global:
            private = "Missing public observer address"
            raise ValueError(private)
        (Path(os.environ["RUNNER_TEMP"]) / "runner-ipv4").write_text(str(ip) + "\n")
        return 0
    return subprocess.run(command(op, os.environ), check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
