"""Credential-free production witness commands, independent of trigger transport."""

import argparse
import ipaddress
import os
import subprocess
import sys
from pathlib import Path

MODULES = {
    "tls": "public_tls_wire",
    "resolver-tls": "public_system_tls",
    "dns": "public_dns_snapshot",
    "issued": "issued_entrance_wire",
    "browser": "syncthing_browser_wire",
    "renewal": "entrance_renewal_wire",
}
SITES = {"home", "nl", "moscow"}


def command(operation, env):
    """Resolve an allowlisted command without interpolating any shell input."""
    if operation == "survivor":
        site = env.get("SURVIVOR")
        if site not in SITES:
            raise ValueError("Expected one isolated survivor per job")
        return ["bash", "ci/quality/runner_entrance_loss.sh", site]
    if operation not in MODULES:
        raise ValueError(f"Not a subprocess witness: {operation}")
    if operation == "issued" and env.get("SITE") not in SITES:
        raise ValueError("Expected an issued-leaf site")
    args = [sys.executable, "-m", "ci.quality." + MODULES[operation]]
    if operation == "renewal":
        change = env.get("REQUIRE_CHANGE")
        if change not in {"true", "false"}:
            raise ValueError("Explicit renewal mode required")
        if env.get("GITHUB_EVENT_NAME") == "schedule" and change != "true":
            raise ValueError("Scheduled renewal requires a changed leaf")
        if change == "true":
            args.append("--require-change")
    return args


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=[*MODULES, "observer", "survivor"])
    op = parser.parse_args().operation
    if (
        os.environ.get("GITHUB_REF") != "refs/heads/main"
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
    ):
        raise SystemExit("Production witnesses require a hosted default-branch run")
    if op == "observer":
        raw = subprocess.check_output(
            ["curl", "-q", "--proto", "=https", "-4fsS", "--max-time", "6", "https://api.ipify.org"]
        )
        ip = ipaddress.IPv4Address(raw.decode("ascii").strip())
        if not ip.is_global:
            raise ValueError("Missing public observer address")
        (Path(os.environ["RUNNER_TEMP"]) / "runner-ipv4").write_text(str(ip) + "\n")
        return 0
    return subprocess.run(command(op, os.environ), check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
