#!/usr/bin/env python3
"""Collect active VPN client metrics for node exporters.

Observes the local VPN entrypoints (3x-ui/xray on this host) and writes
Prometheus textfile metrics:

* socrat_vpn_trojan_connections - total established TCP streams on inbound
  ports, a transport level intensity signal. Multiplexed clients (XHTTP,
  gRPC, mux) hold many streams at once, so this number is deliberately not
  a client count.
* socrat_vpn_active_clients - VPN client accounts (xray emails) whose
  traffic counters grew within the activity window, i.e. clients currently
  passing traffic. Counted from the xray expvar endpoint, so scanners that
  never authenticate and carrier NAT duplicates never inflate the number.
* socrat_vpn_client_active{email=...} - per-account activity so individual
  clients can be inspected without ssh.

PRIVATE_172_LOW/PRIVATE_172_HIGH are the fourth-octet bounds of the
172.16.0.0/12 private block. IGNORED_PEER_PREFIXES are the peer
prefixes the collector never counts: loopback, the 0.0.0.0/8 corner,
and the private ranges not covered by that 172.16.0.0/12 check.
IPV4_MAPPED_PREFIX is how ss shows an IPv4 peer reached over an IPv6
socket. The state and metric files are world-readable because
node_exporter runs as another user (PUBLIC_READABLE_MODE).
FALLBACK_MARKER is latched by the failover role while the VPS serves
traffic through the fallback path. The xray expvar endpoint and the
3x-ui database (DEFAULT_METRICS_URL/DEFAULT_XUI_DB) are both local to
this host.
"""

import argparse
import json
import os
import sqlite3
import subprocess
import tempfile
import time
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

PRIVATE_172_LOW = 16
PRIVATE_172_HIGH = 31
IGNORED_PEER_PREFIXES = ("10.", "127.", "192.168.", "0.")
IPV4_MAPPED_PREFIX = "::ffff:"
PUBLIC_READABLE_MODE = 0o644
FALLBACK_MARKER = "/var/lib/homelab-vpn-failover/active"
DEFAULT_METRICS_URL = "http://127.0.0.1:11112/debug/vars"
DEFAULT_XUI_DB = "/etc/x-ui/x-ui.db"

type Counters = dict[str, int]
type CounterState = dict[str, dict[str, float]]


def peer_host(line: str) -> str | None:
    """Extract the peer host from an ss line, mapping IPv4-in-IPv6 to dotted form."""
    tokens = [token for token in line.split() if ":" in token]
    if not tokens:
        return None
    token = tokens[-1]
    host = token.split("]", 1)[0].lstrip("[") if token.startswith("[") else token.rsplit(":", 1)[0]
    return host.removeprefix(IPV4_MAPPED_PREFIX)


def is_private(host: str) -> bool:
    """Return whether the collector ignores this peer as loopback, local, or private."""
    if ":" in host:
        return True
    if host.startswith(IGNORED_PEER_PREFIXES):
        return True
    if host.startswith("172."):
        try:
            second = int(host.split(".")[1])
        except (IndexError, ValueError):
            return False
        return PRIVATE_172_LOW <= second <= PRIVATE_172_HIGH
    return False


def observe_streams(ports: Sequence[int]) -> int:
    """Return established TCP stream count on the given local ports."""
    filters = " or ".join(f"sport = :{port}" for port in ports)
    result = subprocess.run(
        ["ss", "-H", "-t", "state", "established", f"( {filters} )"],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    return len([line for line in result.stdout.splitlines() if line.strip()])


def read_xray_user_counters(url: str, timeout: float) -> Counters:
    """Read cumulative per-user traffic counters from the xray expvar endpoint."""
    with urllib.request.urlopen(url, timeout=timeout) as response:
        payload = json.load(response)
    users = cast("Mapping[str, Mapping[str, object]]", payload["stats"]["user"])
    return {
        email: int(str(usage.get("downlink", 0))) + int(str(usage.get("uplink", 0)))
        for email, usage in users.items()
    }


def read_registered_clients(db_path: str) -> int | None:
    """Count unique enabled client emails across all 3x-ui inbounds."""
    try:
        connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return None
    try:
        rows = connection.execute("select settings from inbounds").fetchall()
        emails = set()
        for (raw,) in rows:
            try:
                settings = json.loads(raw)
            except (TypeError, ValueError):
                continue
            for client in settings.get("clients", []):
                if client.get("enable", True) and client.get("email"):
                    emails.add(client["email"])
        return len(emails)
    except sqlite3.Error:
        return None
    finally:
        connection.close()


def active_users(counters: Counters, state: CounterState, now: float, window: float) -> list[str]:
    """Merge new counters into the state and return accounts active in the window.

    Refreshes each account's last-activity timestamp when its cumulative counter
    grew, drops accounts xray no longer reports, and returns the accounts that
    transferred traffic within `window` seconds of `now`.
    """
    last_active = state.setdefault("last_active", {})
    previous = state.setdefault("counters", {})
    for email, total in counters.items():
        if total > previous.get(email, total):
            last_active[email] = now
    for email in list(last_active):
        if email not in counters:
            del last_active[email]
            previous.pop(email, None)
    state["counters"] = dict(counters)
    return sorted(email for email, when in last_active.items() if now - when <= window)


def write_state(path: str, state: CounterState) -> None:
    """Persist the counter snapshot atomically through a temporary file."""
    destination = Path(path)
    handle, name = tempfile.mkstemp(dir=str(destination.parent), prefix=".vpn-state-")
    temporary = Path(name)
    try:
        with os.fdopen(handle, "w") as stream:
            json.dump(state, stream)
        temporary.chmod(PUBLIC_READABLE_MODE)
        temporary.replace(destination)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def write_metrics(
    path: str,
    streams: int,
    users: Sequence[str],
    *,
    success: bool,
    registered: int = 0,
    fallback_marker: str = FALLBACK_MARKER,
) -> None:
    """Publish the gauge set atomically, clearing stale values on failure."""
    timestamp = time.time()
    lines = [
        (
            "# HELP socrat_vpn_fallback_active Whether native VPN fallback mode is "
            "latched on this VPS."
        ),
        "# TYPE socrat_vpn_fallback_active gauge",
        f"socrat_vpn_fallback_active {int(Path(fallback_marker).exists())}",
        (
            "# HELP socrat_vpn_trojan_connections Established TCP streams on the "
            "local VPN entrypoint ports."
        ),
        "# TYPE socrat_vpn_trojan_connections gauge",
        f"socrat_vpn_trojan_connections {streams}",
        (
            "# HELP socrat_vpn_active_clients VPN client accounts that transferred "
            "traffic within the activity window."
        ),
        "# TYPE socrat_vpn_active_clients gauge",
        f"socrat_vpn_active_clients {len(users)}",
        (
            "# HELP socrat_vpn_registered_clients VPN client accounts registered on "
            "the xray server, active or not."
        ),
        "# TYPE socrat_vpn_registered_clients gauge",
        f"socrat_vpn_registered_clients {registered}",
        (
            "# HELP socrat_vpn_client_active Whether this VPN client account "
            "transferred traffic within the activity window."
        ),
        "# TYPE socrat_vpn_client_active gauge",
    ]
    lines.extend(f'socrat_vpn_client_active{{email="{email}"}} 1' for email in sorted(users))
    lines.extend(
        [
            (
                "# HELP socrat_vpn_collection_success Whether the last VPN metric "
                "collection succeeded."
            ),
            "# TYPE socrat_vpn_collection_success gauge",
            f"socrat_vpn_collection_success {1 if success else 0}",
            (
                "# HELP socrat_vpn_collection_timestamp_seconds Unix time of the "
                "last successful VPN metric collection."
            ),
            "# TYPE socrat_vpn_collection_timestamp_seconds gauge",
            f"socrat_vpn_collection_timestamp_seconds {timestamp if success else 0}",
            "",
        ]
    )
    destination = Path(path)
    handle, name = tempfile.mkstemp(dir=str(destination.parent), prefix=".vpn-prom-")
    temporary = Path(name)
    try:
        with os.fdopen(handle, "w") as stream:
            stream.write("\n".join(lines))
        temporary.chmod(PUBLIC_READABLE_MODE)
        temporary.replace(destination)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def try_load_state(path: str) -> CounterState:
    """Load the previous counter snapshot, treating any damage as a clean slate."""
    try:
        with Path(path).open() as stream:
            data = json.load(stream)
        if isinstance(data, dict):
            return cast("CounterState", data)
    except (OSError, ValueError):
        pass
    return {}


def collect(
    ports: Sequence[int],
    metrics_url: str,
    metrics_timeout: float,
    window: float,
    output: str,
    state_path: str,
    xui_db: str = DEFAULT_XUI_DB,
) -> int:
    """Collect one VPN snapshot and publish it, reporting failure as exit code 1."""
    try:
        streams = observe_streams(ports)
        counters = read_xray_user_counters(metrics_url, metrics_timeout)
        state = try_load_state(state_path)
        users = active_users(counters, state, time.time(), window)
        write_state(state_path, state)
    except (subprocess.SubprocessError, OSError, ValueError, KeyError):
        write_metrics(output, 0, [], success=False)
        return 1
    registered = read_registered_clients(xui_db)
    if registered is None:
        registered = len(counters)
    write_metrics(output, streams, users, success=True, registered=registered)
    return 0


def _ports(raw: str) -> list[int]:
    """Parse the comma-separated entrypoint port list the operator configured."""
    ports: list[int] = []
    for entry in raw.split(","):
        item = entry.strip()
        if item:
            ports.append(int(item))
    if not ports:
        message = "at least one TCP port is required"
        raise argparse.ArgumentTypeError(message)
    return ports


def main() -> int:
    """Run one collection cycle from the command-line configuration."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--ports", type=_ports, required=True, help="comma-separated local VPN entrypoint TCP ports"
    )
    parser.add_argument(
        "--xray-metrics-url",
        default=DEFAULT_METRICS_URL,
        help="xray expvar endpoint exposing per-user counters",
    )
    parser.add_argument(
        "--xray-timeout",
        type=float,
        default=5.0,
        help="HTTP timeout for the xray expvar endpoint in seconds",
    )
    parser.add_argument(
        "--activity-window",
        type=float,
        default=60.0,
        help="seconds of counter silence before a client stops counting as active",
    )
    parser.add_argument(
        "--xui-db",
        default=DEFAULT_XUI_DB,
        help="3x-ui sqlite database with the registered client list",
    )
    parser.add_argument(
        "--state",
        required=True,
        help="state file keeping the previous snapshot of per-user counters",
    )
    parser.add_argument("--output", required=True, help="Prometheus textfile output path")
    args = parser.parse_args()

    return collect(
        args.ports,
        args.xray_metrics_url,
        args.xray_timeout,
        args.activity_window,
        args.output,
        args.state,
        args.xui_db,
    )


if __name__ == "__main__":
    raise SystemExit(main())
