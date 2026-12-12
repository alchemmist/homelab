#!/usr/bin/env python3
"""Exec pinned upstream stdio binaries; this script implements no MCP tools/protocol."""

import importlib.util
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "mcp_credentials", Path(__file__).with_name("mcp-credential.py")
)
if spec is None or spec.loader is None:
    failure = "mcp-credential.py loader unavailable"
    raise RuntimeError(failure)
creds = importlib.util.module_from_spec(spec)
spec.loader.exec_module(creds)
BASE = Path.home() / ".local/share/homelab/mcp"
EXPECTED_ARGC = 2


def command(name: str) -> tuple[list[str], dict[str, str]]:
    """Build the argv and environment for one pinned official MCP server.

    The metrics datasource intentionally points to Thanos, not
    directly to the TSDB; v0.18.0 --prometheus.backend overrides the
    tool allowlist even for prometheus, so it is omitted — core
    query APIs are Thanos-compatible — and the ancillary web listener
    is restricted so stdio never opens :8080.
    """
    env = dict(os.environ)
    if name == "argocd":
        env.update(
            ARGOCD_BASE_URL="https://argocd.socrat.alchemmist.xyz",
            ARGOCD_API_TOKEN=creds.read_private(Path.home() / creds.FILES["argocd"]),
            MCP_READ_ONLY="true",
        )
        args = [
            "node",
            str(BASE / "npm/node_modules/argocd-mcp/dist/index.js"),
            "stdio",
        ]
    elif name == "metrics":
        args = [
            str(BASE / "prometheus-0.18.0/prometheus-mcp-server"),
            "--mcp.transport=stdio",
            "--web.listen-address=127.0.0.1:0",
            "--prometheus.url=https://grafana.socrat.alchemmist.xyz/api/datasources/proxy/uid/prometheus",
            "--http.config=" + str(Path.home() / ".config/homelab/mcp/metrics-http.yaml"),
            "--mcp.tools=build_info",
            "--prometheus.truncation-limit=100",
            "--prometheus.timeout=30s",
        ]
    elif name == "umami":
        env.update(
            UMAMI_URL="https://umami.alchemmist.xyz",
            UMAMI_API_TOKEN=creds.read_private(Path.home() / creds.FILES["umami"]),
        )
        args = ["node", str(BASE / "npm/node_modules/@umami/mcp/bin/umami-mcp.js")]
    else:
        msg = "Unknown official MCP server"
        raise ValueError(msg)
    return args, env


def main() -> None:
    """Exec the pinned official MCP server named on the command line."""
    if len(sys.argv) != EXPECTED_ARGC or sys.argv[1] not in ("argocd", "metrics", "umami"):
        msg = "Usage: run-official-mcp.py {argocd|metrics|umami}"
        raise SystemExit(msg)
    try:
        args, env = command(sys.argv[1])
        os.execvpe(args[0], args, env)
    except (OSError, ValueError):
        msg = (
            "Official MCP prerequisite missing/unsafe; "
            "run .agents/setup-official-mcp.py (no tokens in logs)."
        )
        raise SystemExit(msg) from None


if __name__ == "__main__":
    main()
