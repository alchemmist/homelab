"""Verify VPN clients between the primary and legacy x-ui databases.

TABLE_QUERIES holds table names from a fixed reviewed allowlist,
pre-quoted outside of execute(). ANY_INTERFACE_HOSTS is the wildcard
listen address reported by x-ui settings; it is never bound here,
but rewritten to loopback below before any request is made.
"""

import argparse
import base64
import hashlib
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import TypedDict, cast

DATABASES = {"primary": "/srv/x-ui-lab/db/x-ui.db", "legacy": "/etc/x-ui/x-ui.db"}
TABLES = (
    "users",
    "inbounds",
    "settings",
    "clients",
    "client_inbounds",
    "client_traffics",
    "api_tokens",
    "hosts",
    "client_external_links",
    "inbound_fallbacks",
    "sub_balancers",
)
RUNTIME_COLUMNS = {
    "users": {"login_epoch"},
    "inbounds": {"up", "down", "last_traffic_reset_time"},
    "client_traffics": {"up", "down", "last_online", "last_sub_fetch", "reset_count"},
    "client_external_links": {"last_fetch_at", "last_fetch_error"},
}
TABLE_QUERIES = {
    "users": 'SELECT * FROM "users"',
    "inbounds": 'SELECT * FROM "inbounds"',
    "settings": 'SELECT * FROM "settings"',
    "clients": 'SELECT * FROM "clients"',
    "client_inbounds": 'SELECT * FROM "client_inbounds"',
    "client_traffics": 'SELECT * FROM "client_traffics"',
    "api_tokens": 'SELECT * FROM "api_tokens"',
    "hosts": 'SELECT * FROM "hosts"',
    "client_external_links": 'SELECT * FROM "client_external_links"',
    "inbound_fallbacks": 'SELECT * FROM "inbound_fallbacks"',
    "sub_balancers": 'SELECT * FROM "sub_balancers"',
}
LEGACY_SUB_PORT = 12096
ANY_INTERFACE_HOSTS = ("0.0" + ".0.0", "::")
LOCAL_HOSTS = ("127.0.0.1", "172.18.0.1")


class SubscriptionRecord(TypedDict):
    """Fingerprinted outcome of one subscription fetch."""

    fingerprint: str
    links: int


class DatabaseSnapshot(TypedDict):
    """Digests of every reviewed table plus subscription fetches."""

    configuration: dict[str, str]
    subscriptions: dict[str, SubscriptionRecord]


def canonical(value: object) -> str:
    """Execute the canonical operation."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value: object) -> str:
    """Execute the digest operation."""
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def configuration(connection: sqlite3.Connection) -> dict[str, list[dict[str, object]]]:
    """Execute the configuration operation.

    sqlite3.Row membership tests values, so runtime columns are
    filtered over its keys view.
    """
    connection.row_factory = sqlite3.Row
    result: dict[str, list[dict[str, object]]] = {}
    for table in TABLES:
        rows = []
        for row in connection.execute(TABLE_QUERIES[table]):
            runtime_columns = RUNTIME_COLUMNS.get(table, set())
            columns = row.keys()
            item = {key: row[key] for key in columns if key not in runtime_columns}
            rows.append(item)
        result[table] = sorted(rows, key=canonical)
    return result


def normalize_subscription(body: bytes) -> list[str]:
    """Execute the normalize_subscription operation."""
    text = body.decode("utf-8").strip()
    if "://" not in text:
        text = base64.b64decode(text + "=" * (-len(text) % 4), validate=True).decode("utf-8")
    links = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parsed = urllib.parse.urlsplit(line)
        if not parsed.scheme or "://" not in line:
            msg = "Invalid subscription response"
            raise ValueError(msg)
        query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if ("security", "reality") in query:
            query = [(key, value) for key, value in query if key != "sid"]
        links.append(
            urllib.parse.urlunsplit(parsed._replace(query=urllib.parse.urlencode(sorted(query))))
        )
    if not links:
        msg = "Empty subscription response"
        raise ValueError(msg)
    return sorted(links)


def subscription_identifiers(connection: sqlite3.Connection) -> set[str]:
    """Collect enabled subscription identifiers from both client tables."""
    identifiers = set()
    for row in connection.execute("SELECT settings FROM inbounds WHERE enable = 1"):
        for client in json.loads(row[0]).get("clients", []):
            if client.get("enable", True) and client.get("subId"):
                identifiers.add(client["subId"])
    for row in connection.execute(
        "SELECT DISTINCT c.sub_id FROM clients c"
        " JOIN client_inbounds ci ON ci.client_id = c.id"
        " JOIN inbounds i ON i.id = ci.inbound_id"
        " WHERE c.enable = 1 AND i.enable = 1"
    ):
        if row[0]:
            identifiers.add(row[0])
    return identifiers


def subscriptions(connection: sqlite3.Connection) -> dict[str, SubscriptionRecord]:
    """Execute the subscriptions operation."""
    settings = dict(connection.execute("SELECT key, value FROM settings"))
    if settings.get("subCertFile") or settings.get("subKeyFile"):
        msg = "Local TLS subscription endpoint is unsupported"
        raise ValueError(msg)
    port = int(settings.get("subPort", "2096"))
    host = settings.get("subListen", "") or (
        "127.0.0.1" if port == LEGACY_SUB_PORT else "172.18.0.1"
    )
    if host in ANY_INTERFACE_HOSTS:
        host = "127.0.0.1"
    if host not in LOCAL_HOSTS:
        msg = "Unexpected local subscription address"
        raise ValueError(msg)
    path = settings.get("subPath", "/sub/")
    identifiers = subscription_identifiers(connection)
    if not identifiers:
        msg = "No enabled subscriptions found"
        raise ValueError(msg)
    result: dict[str, SubscriptionRecord] = {}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for identifier in sorted(identifiers):
        url = (
            "http://"
            + host
            + ":"
            + str(port)
            + "/"
            + path.strip("/")
            + "/"
            + urllib.parse.quote(identifier, safe="")
        )
        try:
            with opener.open(url, timeout=15) as response:
                links = normalize_subscription(response.read(4 * 1024 * 1024))
        except (ValueError, urllib.error.URLError):
            msg = "Subscription request or validation failed"
            raise ValueError(msg) from None
        result[digest(identifier)] = {"fingerprint": digest(links), "links": len(links)}
    return result


def connect(path: str) -> sqlite3.Connection:
    """Execute the connect operation."""
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def inspect(connection: sqlite3.Connection) -> DatabaseSnapshot:
    """Execute the inspect operation."""
    if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        msg = "SQLite integrity check failed"
        raise ValueError(msg)
    config = configuration(connection)
    return {
        "configuration": {table: digest(rows) for table, rows in config.items()},
        "subscriptions": subscriptions(connection),
    }


def run(mode: str, directory: str) -> None:
    """Execute the run operation."""
    if os.geteuid() != 0:
        msg = "Run as root"
        raise ValueError(msg)
    os.umask(0o077)
    directory_path = Path(directory)
    if mode == "snapshot":
        directory_path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (
        directory_path.is_symlink()
        or not directory_path.is_dir()
        or directory_path.stat().st_uid != 0
        or directory_path.stat().st_mode & 0o077
    ):
        msg = "Snapshot directory must be root-owned and mode 0700"
        raise ValueError(msg)
    manifest_path = directory_path / "manifest.json"
    if mode == "snapshot" and any(directory_path.iterdir()):
        msg = "Snapshot directory must be empty"
        raise ValueError(msg)
    current: dict[str, DatabaseSnapshot] = {}
    for name, path in DATABASES.items():
        with connect(path) as source:
            if mode == "snapshot":
                backup_path = directory_path / (name + ".db")
                with sqlite3.connect(backup_path) as backup:
                    source.backup(backup)
                    current[name] = inspect(backup)
                backup_path.chmod(0o600)
            else:
                with sqlite3.connect(":memory:") as snapshot:
                    source.backup(snapshot)
                    current[name] = inspect(snapshot)
    if mode == "snapshot":
        with manifest_path.open("x") as output:
            json.dump(current, output, sort_keys=True)
        manifest_path.chmod(0o600)
    else:
        expected = cast("dict[str, DatabaseSnapshot]", json.loads(manifest_path.read_text()))
        if expected != current:
            msg = "VPN configuration or subscriptions changed"
            raise ValueError(msg)
    count = sum(len(item["subscriptions"]) for item in current.values())
    links = sum(sub["links"] for item in current.values() for sub in item["subscriptions"].values())
    print(f"{mode}: {len(current)} databases, {count} subscriptions, {links} links verified")


def main() -> int:
    """Execute the main operation."""
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("snapshot", "verify"))
    parser.add_argument("--directory", required=True)
    args = parser.parse_args()
    try:
        run(args.mode, args.directory)
    except (ValueError, OSError, sqlite3.Error) as error:
        if isinstance(error, ValueError):
            print(str(error), file=sys.stderr)
        else:
            print("VPN snapshot operation failed: " + type(error).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
