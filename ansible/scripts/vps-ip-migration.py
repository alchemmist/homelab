#!/usr/bin/env python3
"""Auditable host/source portion of a VPS IPv4 migration; no implicit apply.

Stdlib only. Never prints configuration contents, peer keys, database rows or
command stderr. This is not a disk backup, GitOps deploy or acceptance runner.
"""

import argparse
import ipaddress
import json
import os
import re
import socket
import sqlite3
import stat
import subprocess
import sys
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Never

MAX_WIREGUARD_PORT = 65536
HOSTS = ("socrat-0", "socrat-1", "socrat-2", "socrat-3")
SOURCE_FILES = (
    "ansible/inventory/direct.yml",
    "ansible/inventory/group_vars/Socrat/cluster.yml",
    "ansible/inventory/host_vars/socrat-2.yml",
    "ansible/roles/public_authoritative_dns/defaults/main.yml",
    "ansible/roles/wireguard_admin_client/defaults/main.yml",
    "ansible/roles/wireguard_tcp_transport/defaults/main.yml",
    "ansible/roles/identity_integrations/files/netbird_oidc.py",
    "ansible/roles/identity_integrations/files/xui_gateway.py",
    "charts/traefik-edge/values.yaml",
    "charts/monitoring-k3s/values.yaml",
    "charts/monitoring-k3s/dashboards/traffic-light.json",
    "charts/rustfs/values-foundation-live.yaml",
    "deploy/netbird/values.yaml",
    "deploy/socrat-bot/values.yaml",
    "ansible/scripts/public_dns_zone.py",
    "scripts/check-public-ingress.py",
    "scripts/netbird-host-router.py",
    "scripts/netbird-independent-relay.py",
    "scripts/netbird-signal-check.py",
    "scripts/netbird-stun.py",
    "scripts/netbird-stun-check.py",
    "scripts/netbird-transport-check.py",
    "scripts/identity-argocd-refresh-smoke.py",
    "scripts/identity-branding-smoke.py",
    "scripts/identity-branding-controls-check.py",
    "scripts/identity-branding-error-mfa-check.py",
    "scripts/identity-nature-smoke.py",
    "scripts/identity-litellm-smoke.py",
    "scripts/identity-xui-gateway-smoke.py",
    "tests/medium/test_inventory.py",
    "tests/medium/vpn/test_wireguard_admin_peers.py",
    "tests/integration/vpn/test_wireguard_admin_client.py",
    "tests/fast/monitoring/test_monitoring_vpn.py",
    "tests/integration/netbird/test_netbird_host_router.py",
    "tests/integration/netbird/test_netbird_host_peer.py",
    "tests/fast/otel/test_otel_scrape_config.py",
    "tests/medium/test_public_dns_zone.py",
    "scripts/public-entry-health.py",
    "ci/vpn/vpn-home-probe.py",
    "ci/vpn/vpn-path-check.py",
    "ci/vpn/vpn-home-session.py",
    "scripts/check-grafana-tv-public.py",
    "deploy/spi-triage/values.yaml",
    "charts/spi-triage/values-off-live.yaml",
    "charts/spi-triage/templates/validate.yaml",
    "tests/medium/access/test_mac_private_mesh.py",
    "tests/medium/test_spi_queue_ui.py",
)
COMMON_FILES = (
    "/usr/local/libexec/public_dns_zone.py",
    "/usr/local/libexec/public-dns-refresh",
    "/etc/wireguard/wg-socrat.conf",
    "/etc/wireguard-tcp-transport/config.yaml",
    "/etc/systemd/system/wireguard-tcp-transport-guard.service",
)
VPS_FILES = (
    "/etc/hosts",
    "/etc/public-coredns/Corefile",
    "/etc/public-coredns/listener.env",
    "/etc/wireguard/params",
    "/etc/x-ui/install-result.env",
)
DATABASES = ("/srv/x-ui-lab/db/x-ui.db", "/etc/x-ui/x-ui.db")


type Apply = bool
type Change = tuple[Path, str, str]


class MigrationError(Exception):
    """Exception raised when the VPS IP migration fails."""


def addresses(old: str, new: str) -> tuple[ipaddress.IPv4Address, ipaddress.IPv4Address]:
    """Validate the two literals as distinct canonical public unicast addresses."""
    try:
        parsed = (ipaddress.IPv4Address(old), ipaddress.IPv4Address(new))
    except ipaddress.AddressValueError:
        msg = "Both addresses must be canonical IPv4 literals"
        raise MigrationError(msg) from None
    if old == new or tuple(str(v) for v in parsed) != (old, new):
        msg = "Require two different canonical IPv4 addresses"
        raise MigrationError(msg)
    if not all(v.is_global and not v.is_multicast and not v.is_reserved for v in parsed):
        msg = "Require public unicast IPv4 addresses"
        raise MigrationError(msg)
    return parsed


def replace_address(text: str, old: str, new: str) -> str:
    """Rewrite bare old literals, never a prefix of a longer number."""
    return re.sub(r"(?<![0-9.])" + re.escape(old) + r"(?![0-9.])", new, text)


def run(argv: Sequence[str]) -> str:
    """Run a command and return stdout; a failure never echoes the stderr.

    stderr may contain credentials or configuration, so it is never
    echoed either.
    """
    result = subprocess.run(argv, capture_output=True, text=True, timeout=120, check=False)
    if result.returncode:
        raise MigrationError("Command failed: " + Path(argv[0]).name)
    return result.stdout


class Preimages:
    """Store of preimage artifacts keyed by label under a root."""

    def __init__(self, root: str | Path, label: str) -> None:
        """Create the private preimage directory for one run."""
        raw = Path(root).expanduser()
        if not raw.is_absolute() or raw.is_symlink():
            msg = "Backup root must be an absolute non-symlink directory"
            raise MigrationError(msg)
        root = raw.resolve()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = root.stat()
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            msg = "Backup root must be owned by caller and mode 0700"
            raise MigrationError(msg)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        self.path = root / (label + "-" + stamp + "-" + uuid.uuid4().hex[:8])
        self.path.mkdir(mode=0o700)

    def target(self, relative: str | Path) -> Path:
        """Resolve a relative path inside the artifact directory, or fail."""
        relative = Path(relative)
        if relative.is_absolute() or ".." in relative.parts:
            msg = "Invalid preimage path"
            raise MigrationError(msg)
        dest = self.path / relative
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        return dest

    def save(self, path: Path, relative: str | Path) -> Path:
        """Copy the produced file to a fresh name inside the directory."""
        dest = self.target(relative)
        with dest.open("xb") as stream:
            stream.write(path.read_bytes())
        dest.chmod(0o600)
        return dest

    def receipt(self, report: Mapping[str, object]) -> None:
        """Write the migration receipt alongside the artifacts."""
        p = self.path / "receipt.json"
        p.write_text(json.dumps(report, indent=2) + "\n")
        p.chmod(0o600)


def refuse_unfinished(root: str | Path | None, label: str) -> None:
    """Stop when an earlier run left an unfinished preimage directory behind."""
    if not root:
        return
    directory = Path(root).expanduser()
    if not directory.is_absolute() or directory.is_symlink():
        msg = "Backup root must be absolute and not a symlink"
        raise MigrationError(msg)
    if directory.exists():
        info = directory.stat()
        if (
            not directory.is_dir()
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) & 0o077
        ):
            msg = "Existing backup root must be caller-owned and mode 0700"
            raise MigrationError(msg)
        for path in directory.glob(label + "-*/receipt.json"):
            state = json.loads(path.read_text()).get("state")
            if state in ("applying", "partial-failure-stop-and-investigate"):
                msg = "Unfinished prior migration: inspect private receipts; no blind rerun"
                raise MigrationError(msg)


def file_plan(paths: Sequence[Path], old: str, new: str) -> list[Change]:
    """Plan the literal replacement for every existing owned configuration file."""
    changes: list[Change] = []
    for path in paths:
        if path.is_symlink():
            msg = "Refusing a symlink configuration file"
            raise MigrationError(msg)
        if not path.exists():
            continue
        if not path.is_file():
            msg = "Expected a regular configuration file"
            raise MigrationError(msg)
        text = path.read_text()
        updated = replace_address(text, old, new)
        if updated != text:
            changes.append((path, text, updated))
    return changes


def write_changes(
    changes: Sequence[Change],
    preimages: Preimages,
    relative: Callable[[Path], str | Path],
) -> None:
    """Rewrite planned files in place, saving a private preimage for each first.

    Owner and mode are preserved and /etc/hosts bind mounts are
    supported; replacements never change syntax, only validated IP
    literals, and preimages survive errors.
    """
    for path, before, after in changes:
        if path.is_symlink() or path.read_text() != before:
            msg = "Configuration drift after planning; stop and re-audit"
            raise MigrationError(msg)
        preimages.save(path, relative(path))
        with path.open("w") as stream:
            stream.write(after)
            stream.flush()
            os.fsync(stream.fileno())


def validate_dns_anchor(text: str, old: str, new: str) -> None:
    """Confirm the DNS owner still anchors HOME and VPS where the plan expects."""
    values: dict[str, str] = {}
    for name in ("HOME", "VPS"):
        match = re.search(r"^" + name + r' = [\'"]([^\'"]+)[\'"]$', text, re.MULTILINE)
        if not match:
            msg = "DNS owner anchors changed; review required"
            raise MigrationError(msg)
        values[name] = match[1]
    if values["VPS"] not in (old, new):
        msg = "VPS anchor differs from both requested addresses"
        raise MigrationError(msg)
    if values["HOME"] in (old, new):
        msg = "Refusing to replace the HOME entrance as a VPS address"
        raise MigrationError(msg)


def repository(
    root: Path,
    old: str,
    new: str,
    *,
    apply: Apply = False,
    backup_root: str | Path | None = None,
) -> dict[str, object]:
    """Plan, and on approval apply, the repository-side source phase of the migration."""
    refuse_unfinished(backup_root, old + "-to-" + new)
    root = Path(root).resolve()
    required = (
        root / "ansible/scripts/public_dns_zone.py",
        root / "charts/traefik-edge/values.yaml",
    )
    if not all(p.is_file() for p in required):
        msg = "Not the reviewed homelab repository"
        raise MigrationError(msg)
    validate_dns_anchor(required[0].read_text(), old, new)
    paths = [root / name for name in SOURCE_FILES]
    if any(not p.resolve().is_relative_to(root) for p in paths):
        msg = "Source path escapes the worktree"
        raise MigrationError(msg)
    if not all(p.is_file() for p in paths):
        msg = "Owned source layout changed; review the explicit manifest"
        raise MigrationError(msg)
    changes = file_plan(paths, old, new)
    report = {
        "component": "repository",
        "apply": apply,
        "changed": False,
        "planned_files": [str(p.relative_to(root)) for p, _, _ in changes],
    }
    if apply and changes:
        dirty = run(
            [
                "git",
                "-C",
                str(root),
                "status",
                "--porcelain=v1",
                "--untracked-files=all",
                "--",
                *SOURCE_FILES,
            ]
        )
        if dirty.strip():
            msg = "Owned source files are dirty; use a clean isolated worktree"
            raise MigrationError(msg)
        if not backup_root:
            msg = "Apply requires a private backup root"
            raise MigrationError(msg)
        dest = Path(backup_root).expanduser().resolve()
        if dest == root or root in dest.parents:
            msg = "Repository preimages must be outside the worktree"
            raise MigrationError(msg)
        store = Preimages(backup_root, old + "-to-" + new)
        report.update(preimages=str(store.path), state="applying")
        store.receipt(report)
        try:
            write_changes(changes, store, lambda p: p.relative_to(root))
            report.update(changed=True, state="source-phase-complete-not-acceptance")
        except Exception:
            report["state"] = "partial-failure-stop-and-investigate"
            store.receipt(report)
            raise
        store.receipt(report)
    return report


def db_plan(path: Path, old: str) -> int:
    """Count hosts whose address equals the old IP, opening the database read-only."""
    if path.is_symlink():
        msg = "Refusing a symlink database"
        raise MigrationError(msg)
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=20) as connection:
        if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            msg = "SQLite quick_check failed; preserve data and investigate"
            raise MigrationError(msg)
        table = connection.execute("SELECT type FROM sqlite_master WHERE name='hosts'").fetchone()
        cols = [r[1] for r in connection.execute("PRAGMA table_info(hosts)")]
        if table != ("table",) or "address" not in cols:
            msg = "3x-ui hosts schema changed; manual review required"
            raise MigrationError(msg)
        count = connection.execute(
            "SELECT count(*) FROM hosts WHERE address = ?", (old,)
        ).fetchone()[0]
        partial = connection.execute(
            "SELECT count(*) FROM hosts WHERE instr(address, ?) > 0 AND address != ?",
            (old, old),
        ).fetchone()[0]
        if partial:
            msg = "Non-literal host address contains old IP; do not rewrite automatically"
            raise MigrationError(msg)
    return int(count)


def backup_database(path: Path, store: Preimages) -> Path:
    """Consistent private preimage only; production connection is read-only."""
    target = store.target("sqlite/" + str(path).lstrip("/"))
    target.touch(mode=0o600, exist_ok=False)
    with (
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=20) as source,
        sqlite3.connect(target) as backup,
    ):
        source.backup(backup)
        if backup.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            msg = "Database preimage failed integrity; stop"
            raise MigrationError(msg)
    return target


def migrate_database(_path: Path, _old: str, _new: str, _store: Preimages) -> Never:
    """Refuse the host migration: panel writes must go through the native API."""
    msg = "Production panel writes require native API; SQL migration prohibited"
    raise MigrationError(msg)


def service_plan(
    services: Sequence[str],
    reviewed: Mapping[str, str] | None = None,
) -> tuple[list[str], list[str]]:
    """Split reviewed units into restartable and dormant from their live state."""
    reviewed = reviewed or {}
    restart, dormant = [], []
    for service in services:
        state = run(["systemctl", "show", service, "-p", "ActiveState", "--value"]).strip()
        if service in reviewed and reviewed[service] != state:
            msg = "Reviewed native service state drifted; re-audit"
            raise MigrationError(msg)
        if (
            state == "activating"
            and run(["systemctl", "show", service, "-p", "SubState", "--value"]).strip()
            != "auto-restart"
        ):
            msg = "Only reviewed auto-restarting native transport may recover"
            raise MigrationError(msg)
        if state != "active" and reviewed.get(service) != state:
            msg = "Affected native service is not active; review before changing it"
            raise MigrationError(msg)
        if state in ("active", "activating"):
            restart.append(service)
        elif state == "inactive":
            dormant.append(service)
        else:
            msg = "Unsupported reviewed native service state"
            raise MigrationError(msg)
    return restart, dormant


def wg_endpoint_changes(text: str, old: str, new: str) -> list[tuple[str, str]]:
    """List reviewed peer key/endpoint retargets found in a WireGuard config body."""
    result: list[tuple[str, str]] = []
    for block in text.split("[Peer]")[1:]:
        key = re.search(r"^PublicKey\s*=\s*([A-Za-z0-9+/]{43}=)\s*$", block, re.MULTILINE)
        endpoint = re.search(r"^Endpoint\s*=\s*([^\s#]+)", block, re.MULTILINE)
        if endpoint and endpoint[1].startswith(old + ":"):
            if not key:
                msg = "Malformed WireGuard peer block"
                raise MigrationError(msg)
            allowed = re.search(r"^AllowedIPs\s*=\s*([^\n#]+)", block, re.MULTILINE)
            if not allowed or "10.250.0.2/32" not in [p.strip() for p in allowed[1].split(",")]:
                msg = "Old endpoint belongs to a different peer; do not retarget it"
                raise MigrationError(msg)
            port = endpoint[1].split(":")[1]
            if not port.isdigit() or not 0 < int(port) < MAX_WIREGUARD_PORT:
                msg = "Invalid WireGuard peer port"
                raise MigrationError(msg)
            result.append((key[1], new + ":" + port))
    return result


def required_services(changes: Sequence[Change]) -> list[str]:
    """Return the systemd units affected by the planned configuration changes."""
    paths = {str(p) for p, _, _ in changes}
    return list(
        dict.fromkeys(
            unit
            for path, unit in (
                (
                    "/etc/systemd/system/wireguard-tcp-transport-guard.service",
                    "wireguard-tcp-transport-guard.service",
                ),
                (
                    "/etc/wireguard-tcp-transport/config.yaml",
                    "wireguard-tcp-transport.service",
                ),
                ("/etc/public-coredns/Corefile", "public-coredns.service"),
                ("/etc/public-coredns/listener.env", "public-coredns.service"),
            )
            if path in paths
        )
    )


def refresh_guard(old_text: str, new: str) -> None:
    """Move the owned WireGuard TCP guard rule from the old to the new address.

    The new owned rule is added before exactly its old counterpart is
    removed.
    """
    match = re.search(
        r"wireguard-tcp-transport-guard.py\s+([A-Za-z0-9_.:-]{1,15})\s+([0-9.]+)\s+([0-9]+)",
        old_text,
    )
    if not match:
        msg = "Unknown guard unit format; manual review required"
        raise MigrationError(msg)
    interface, old, port = match.groups()
    run(
        [
            sys.executable,
            "/usr/local/libexec/wireguard-tcp-transport-guard.py",
            interface,
            new,
            port,
        ]
    )
    rule = [
        "-i",
        interface,
        "-s",
        old,
        "-p",
        "udp",
        "--sport",
        port,
        "--dport",
        port,
        "-m",
        "comment",
        "--comment",
        "homelab-wg-tcp-direct-guard",
        "-j",
        "DROP",
    ]
    check = subprocess.run(
        ["iptables", "-w", "10", "-C", "INPUT", *rule],
        capture_output=True,
        timeout=30,
        check=False,
    )
    if check.returncode == 0:
        run(["iptables", "-w", "10", "-D", "INPUT", *rule])
    elif check.returncode != 1:
        msg = "Unable to inspect old owned guard rule"
        raise MigrationError(msg)


def require_assigned_address(hostname: str, new: str) -> None:
    """Refuse migration unless the VPS provider already assigned the new IPv4."""
    if hostname != "socrat-2":
        return
    links = json.loads(run(["ip", "-j", "-4", "addr", "show"]))
    assigned = [a["local"] for link in links for a in link.get("addr_info", [])]
    if new not in assigned:
        msg = "Provider has not assigned new IPv4 on this VPS"
        raise MigrationError(msg)


def collect_peer_and_guard_changes(
    changes: "Sequence[Change]", old: str, new: str
) -> list[tuple[str, str]]:
    """Collect WireGuard endpoint updates and refuse unknown guard unit shapes."""
    peers: list[tuple[str, str]] = []
    for path, before, _ in changes:
        if str(path) == "/etc/wireguard/wg-socrat.conf":
            peers += wg_endpoint_changes(before, old, new)
        if str(path).endswith("wireguard-tcp-transport-guard.service") and not re.search(
            r"wireguard-tcp-transport-guard.py\s+\S+\s+" + re.escape(old) + r"\s+\d+",
            before,
        ):
            msg = "Unknown guard unit format"
            raise MigrationError(msg)
    return peers


def host(
    hostname: str,
    old: str,
    new: str,
    *,
    apply: bool = False,
    backup_root: str | Path | None = None,
    allow_service_restarts: bool = False,
    require_assigned: bool = False,
    reviewed_service_states: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Plan, and on approval apply, the host-side phase of the migration.

    Unanticipated errors can include SQL rows, secrets or command
    arguments, so the failure handler prints no error details.
    """
    if hostname not in HOSTS or socket.gethostname().split(".")[0] != hostname:
        msg = "Unexpected host identity"
        raise MigrationError(msg)
    refuse_unfinished(backup_root, hostname + "-" + old + "-to-" + new)
    if require_assigned:
        require_assigned_address(hostname, new)
    paths = [Path(p) for p in COMMON_FILES + (VPS_FILES if hostname == "socrat-2" else ())]
    if not Path("/etc/wireguard/wg-socrat.conf").is_file():
        msg = "Required WireGuard configuration is missing"
        raise MigrationError(msg)
    if hostname in HOSTS[:3] and not Path("/usr/local/libexec/public_dns_zone.py").is_file():
        msg = "Required authoritative DNS owner is missing"
        raise MigrationError(msg)
    dns_owner = Path("/usr/local/libexec/public_dns_zone.py")
    if dns_owner.is_file():
        validate_dns_anchor(dns_owner.read_text(), old, new)
    changes = file_plan(paths, old, new)
    peers = collect_peer_and_guard_changes(changes, old, new)
    databases: dict[str, int] = {}
    if hostname == "socrat-2":
        if not Path(DATABASES[0]).is_file():
            msg = "Primary 3x-ui database missing"
            raise MigrationError(msg)
        databases = {p: db_plan(Path(p), old) for p in DATABASES if Path(p).exists()}
    services = required_services(changes)
    restart_services, dormant_services = service_plan(services, reviewed_service_states)
    report = {
        "component": "host",
        "host": hostname,
        "apply": apply,
        "changed": False,
        "planned_files": [str(p) for p, _, _ in changes],
        "planned_database_address_rows": databases,
        "planned_native_service_restarts": restart_services,
        "dormant_services_preserved": dormant_services,
        "planned_wg_endpoint_updates": len(peers),
        "xui_reload_required": False,
        "native_api_address_migration_pending": bool(databases.get(DATABASES[0], 0)),
    }
    if apply and changes:
        if os.geteuid() != 0 or not backup_root or not allow_service_restarts:
            msg = "Host apply requires root, private backup root and restart approval"
            raise MigrationError(msg)
        store = Preimages(backup_root, hostname + "-" + old + "-to-" + new)
        apply_host_changes(
            hostname, changes, databases, peers, restart_services, services, new, store, report
        )
    return report


def apply_host_changes(
    hostname: str,
    changes: Sequence[Change],
    databases: Mapping[str, int],
    peers: Sequence[tuple[str, str]],
    restart_services: Sequence[str],
    services: Sequence[str],
    new: str,
    store: Preimages,
    report: dict[str, object],
) -> None:
    """Apply the planned file, peer and service changes, recording receipts at each step."""
    report["preimages"] = str(store.path)
    report["state"] = "applying"
    store.receipt(report)
    try:
        write_changes(changes, store, lambda p: str(p).lstrip("/"))
        report["database_address_rows_updated"] = {}
        for db_path, count in databases.items():
            if count:
                backup_database(Path(db_path), store)
        for key, endpoint in peers:
            run(["wg", "set", "wg-socrat", "peer", key, "endpoint", endpoint])
        if "wireguard-tcp-transport-guard.service" in services:
            run(["systemctl", "daemon-reload"])
            if "wireguard-tcp-transport-guard.service" in restart_services:
                before = next(
                    text
                    for p, text, _ in changes
                    if str(p).endswith("wireguard-tcp-transport-guard.service")
                )
                refresh_guard(before, new)
        for service in restart_services:
            run(["systemctl", "restart", service])
        if hostname in HOSTS[:3] and any(
            str(p).startswith("/usr/local/libexec/public") or str(p) == "/etc/hosts"
            for p, _, _ in changes
        ):
            run(["/usr/local/libexec/public-dns-refresh"])
        report.update(changed=True, state="host-phase-complete-not-acceptance")
    except Exception:
        report["state"] = "partial-failure-stop-and-investigate"
        store.receipt(report)
        raise
    store.receipt(report)


def main() -> int:
    """Run one component of the migration and print a single-line JSON report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("component", choices=["repository", "host"])
    parser.add_argument("--old-ip", required=True)
    parser.add_argument("--new-ip", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup-root")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--host", choices=HOSTS)
    parser.add_argument("--require-assigned", action="store_true")
    parser.add_argument("--allow-service-restarts", action="store_true")
    parser.add_argument("--reviewed-service-states", type=json.loads, default={})
    args = parser.parse_args()
    os.umask(0o077)
    if args.component == "repository" and args.root is None:
        msg = "Repository root is required"
        raise MigrationError(msg)
    try:
        addresses(args.old_ip, args.new_ip)
        if args.component == "repository":
            report = repository(
                args.root, args.old_ip, args.new_ip, apply=args.apply, backup_root=args.backup_root
            )
        else:
            report = host(
                args.host,
                args.old_ip,
                args.new_ip,
                apply=args.apply,
                backup_root=args.backup_root,
                allow_service_restarts=args.allow_service_restarts,
                require_assigned=args.require_assigned,
                reviewed_service_states=args.reviewed_service_states,
            )
        print(json.dumps(report, sort_keys=True))
    except MigrationError as error:
        print(json.dumps({"ok": False, "error": str(error)}), file=sys.stderr)
        return 1
    except (
        OSError,
        ValueError,
        RuntimeError,
        ImportError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as error:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error_type": type(error).__name__,
                    "action": "stop; inspect private preimages; no automatic rollback",
                }
            ),
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
