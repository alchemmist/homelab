#!/usr/bin/env python3
"""Restore an encrypted snapshot into disposable, socket-only PostgreSQL (not production)."""

import argparse
import io
import json
import shlex
import subprocess
import tarfile
import tempfile
import time
import uuid
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import cast

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

spec = spec_from_file_location("backup", Path(__file__).with_name("identity-backup.py"))
if spec is None or spec.loader is None:
    msg = "Cannot load identity-backup module"
    raise RuntimeError(msg)
b = module_from_spec(spec)
spec.loader.exec_module(b)


def _sqlite_member(tar: tarfile.TarFile, name: str) -> bytes:
    """Read one archive member; restore checks only touch verified snapshots."""
    return cast("io.BufferedReader", tar.extractfile(name)).read()


def _restore_webui_database(tar: tarfile.TarFile) -> None:
    """Restore the SQLite WebUI snapshot into a private immutable copy.

    SQLite backups may retain a WAL-mode header; read an
    immutable private temp file rather than trying to open
    WAL sidecars for an in-memory DB.
    """
    import sqlite3

    temporary = tempfile.TemporaryDirectory(prefix="identity-sqlite-restore-")
    __import__("atexit").register(temporary.cleanup)
    database = Path(temporary.name) / "webui.db"
    b.save(database, _sqlite_member(tar, "webui.db"))
    connection = sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)
    if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        msg = "SQLite integrity failed"
        raise RuntimeError(msg)
    ids = {r[0] for r in connection.execute("SELECT id FROM user")}
    expected = {
        u["openWebuiUserId"]
        for u in json.loads(
            (
                Path(__file__).resolve().parents[1] / "deploy/identity/account-mappings.json"
            ).read_text()
        ).values()
    }
    if not expected <= ids:
        msg = "Reviewed original WebUI identities missing"
        raise RuntimeError(msg)
    connection.close()
    temporary.cleanup()
    print(
        json.dumps(
            {
                "sqliteRestore": "passed",
                "reviewedUserIdsPreserved": len(expected),
                "fullApplicationRecoveryTested": False,
            }
        )
    )


def _verify_database_dump(tar: tarfile.TarFile, service: str) -> tuple[bytes, int]:
    """Peek the SQL dump and registry blobs without extracting host paths.

    getmembers is enumerated but never extracted to host
    paths.
    """
    if service == "authentik":
        json.load(cast("io.BufferedReader", tar.extractfile("credentials.json")))
        with tarfile.open(fileobj=io.BytesIO(_sqlite_member(tar, "data.tar"))) as data:
            data.getmembers()
        return _sqlite_member(tar, "database.dump"), 0
    import hashlib

    blobs = 0
    with tarfile.open(fileobj=io.BytesIO(_sqlite_member(tar, "registry.tar"))) as registry:
        for member in registry.getmembers():
            if member.isfile() and member.name.endswith("/data"):
                raw = registry.extractfile(member)
                digest = hashlib.sha256(raw.read() if raw else b"").hexdigest()
                if member.name.split("/")[-2] != digest:
                    msg = "Harbor blob checksum mismatch"
                    raise RuntimeError(msg)
                blobs += 1
    if not blobs:
        msg = "No registry blobs in snapshot"
        raise RuntimeError(msg)
    return _sqlite_member(tar, "database.dump"), blobs


AUTHENTIK_GROUP_CHECK = """
WITH required(name, elevated) AS (VALUES
    ('homelab-owner', true),
    ('homelab-platform-operator', false),
    ('homelab-project-maintainer', false),
    ('homelab-observer', false),
    ('homelab-machine-owner', false),
    ('homelab-chat-user', false),
    ('argocd-kosm-operator', false),
    ('lms-students', false),
    ('lms-teachers', false)
), matches AS (
    SELECT r.name FROM required r JOIN authentik_core_group g ON g.name = r.name
    GROUP BY r.name
    HAVING count(*) = 1 AND sum(CASE WHEN g.is_superuser = r.elevated THEN 1 ELSE 0 END) = 1
)
SELECT count(*) FROM matches
"""


def _check_identity_rows(service: str, count: int) -> dict[str, object]:
    """Verify required rows only, not membership or other privilege grants."""
    if count != {"authentik": 9, "harbor": 1}[service]:
        msg = "Required identities missing, duplicated or inconsistent"
        raise RuntimeError(msg)
    result: dict[str, object] = {"verifiedIdentityRows": count}
    if service == "authentik":
        result.update(
            identityScope="legacyGroupNamesAndSuperuserFlags", effectiveAccessVerified=False
        )
    return result


def _run_restore_pod(service: str, dump: bytes, blobs: int) -> None:
    """Spawn a disposable socket-only PostgreSQL pod and restore the dump."""
    name = "identity-restore-" + uuid.uuid4().hex[:10]
    k = ["kubectl", "--kubeconfig", "/etc/rancher/k3s/k3s.yaml", "-n", "identity"]

    def run(argv: list[str], data: bytes | None = None) -> bytes:
        cmd = "env K3S_CONFIG_FILE=/dev/null " + shlex.join(k + argv)
        result = subprocess.run(
            [*b.SSH, cmd], input=data, capture_output=True, timeout=300, check=False
        )
        if result.returncode:
            msg = "Isolated restore operation failed (details suppressed)"
            raise RuntimeError(msg)
        out: bytes = result.stdout
        return out

    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "namespace": "identity"},
        "spec": {
            "nodeSelector": {"kubernetes.io/hostname": "socrat-0"},
            "restartPolicy": "Never",
            "automountServiceAccountToken": False,
            "containers": [
                {
                    "name": "postgres",
                    "image": "postgres:17.11-trixie"
                    if service == "authentik"
                    else "postgres:18.6-trixie",
                    "args": ["-c", "listen_addresses="],
                    "env": [
                        {"name": "POSTGRES_HOST_AUTH_METHOD", "value": "trust"},
                        {"name": "PGDATA", "value": "/var/lib/postgresql/data/pgdata"},
                    ],
                    "resources": {
                        "requests": {
                            "cpu": "10m",
                            "memory": "128Mi",
                            "ephemeral-storage": "256Mi",
                        },
                        "limits": {"memory": "512Mi", "ephemeral-storage": "2Gi"},
                    },
                    "volumeMounts": [{"name": "data", "mountPath": "/var/lib/postgresql/data"}],
                    "readinessProbe": {
                        "exec": {"command": ["pg_isready", "-U", "postgres"]},
                        "initialDelaySeconds": 5,
                    },
                }
            ],
            "volumes": [{"name": "data", "emptyDir": {"sizeLimit": "2Gi"}}],
        },
    }
    try:
        run(["create", "-f", "-"], json.dumps(pod).encode())
        run(["wait", "--for=condition=Ready", "pod/" + name, "--timeout=180s"])
        run(
            [
                "exec",
                "-i",
                name,
                "--",
                "pg_restore",
                "-U",
                "postgres",
                "-d",
                "postgres",
                "--no-owner",
                "--exit-on-error",
            ],
            dump,
        )
        query = (
            AUTHENTIK_GROUP_CHECK
            if service == "authentik"
            else "SELECT count(*) FROM harbor_user WHERE username='admin' AND deleted=false"
        )
        count = int(
            run(
                [
                    "exec",
                    name,
                    "--",
                    "psql",
                    "-U",
                    "postgres",
                    "-d",
                    "postgres",
                    "-Atc",
                    query,
                ]
            )
            .decode()
            .strip()
        )
        print(
            json.dumps(
                {
                    "databaseRestore": "passed",
                    "service": service,
                    **_check_identity_rows(service, count),
                    "verifiedBlobs": blobs if service == "harbor" else None,
                    "fullApplicationRecoveryTested": False,
                }
            )
        )
    finally:
        run(
            [
                "delete",
                "pod",
                name,
                "--ignore-not-found",
                "--wait=true",
                "--timeout=60s",
            ]
        )


LITELLM_CHECK = """
SELECT EXISTS (SELECT FROM public."LiteLLM_UserTable")
   AND EXISTS (SELECT FROM public."LiteLLM_VerificationToken")
   AND EXISTS (SELECT FROM public._prisma_migrations)
"""

DUMP_MEMBER_MISSING = "Missing or ambiguous LiteLLM archive member"
DUMP_FORMAT_UNEXPECTED = "Expected PostgreSQL custom dump"
LOCAL_TOOL_FAILED = "Local {tool} failed (details suppressed)"
POSTGRES_VERSION_UNSUPPORTED = "PostgreSQL 18 required"
PRIVATE_SOCKET_UNAVAILABLE = "Private PostgreSQL socket unavailable"
LITELLM_TABLES_EMPTY = "Required LiteLLM tables empty"


def _litellm_dump(tar: tarfile.TarFile) -> bytes:
    """Accept only a single regular dump accompanied by the snapshot metadata."""
    for name in ("database.dump", "deployment.json", "config.json", "secrets.json"):
        members = [m for m in tar if m.name == name]
        if len(members) != 1 or not members[0].isfile() or not members[0].size:
            raise ValueError(DUMP_MEMBER_MISSING)
    dump = _sqlite_member(tar, "database.dump")
    if not dump.startswith(b"PGDMP"):
        raise ValueError(DUMP_FORMAT_UNEXPECTED)
    return dump


def _local_litellm(dump: bytes, binaries: Path) -> None:
    """Rehearse a trusted dump as a non-superuser on a private PG18 socket."""
    binaries = binaries.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="litellm-pg-", dir="/tmp") as work:
        env = {"PATH": f"{binaries}:/usr/bin:/bin", "HOME": work, "LC_ALL": "C"}
        data = str(Path(work) / "data")

        def run(tool: str, *args: str, payload: bytes = b"") -> bytes:
            result = subprocess.run(
                [str(binaries / tool), *args],
                input=payload,
                cwd=work,
                env=env,
                capture_output=True,
                timeout=300,
                check=False,
            )
            if result.returncode:
                raise RuntimeError(LOCAL_TOOL_FAILED.format(tool=tool))
            return result.stdout.strip()

        if b"(PostgreSQL) 18." not in run("postgres", "--version"):
            raise ValueError(POSTGRES_VERSION_UNSUPPORTED)
        run(
            "initdb",
            "-D",
            data,
            "-U",
            "restore_admin",
            "--auth-local=trust",
            "--auth-host=reject",
            "--locale=C",
            "--encoding=UTF8",
        )
        connection = ["-h", work, "-p", "25432", "-d", "postgres"]
        admin = [*connection, "-U", "restore_admin"]
        owner = [*connection, "-U", "restore_user"]
        with subprocess.Popen(
            [
                str(binaries / "postgres"),
                "-D",
                data,
                "-k",
                work,
                "-p",
                "25432",
                "-c",
                "listen_addresses=",
                "-c",
                "unix_socket_permissions=0700",
            ],
            cwd=work,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as server:
            try:
                deadline = time.monotonic() + 30
                while server.poll() is None and time.monotonic() < deadline:
                    try:
                        if run("psql", *admin, "-XAtc", "SHOW listen_addresses") == b"":
                            break
                    except RuntimeError:
                        time.sleep(0.1)
                else:
                    raise RuntimeError(PRIVATE_SOCKET_UNAVAILABLE)
                run(
                    "psql",
                    *admin,
                    "-XAt",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-c",
                    "CREATE ROLE restore_user LOGIN; GRANT CREATE ON SCHEMA public TO restore_user",
                )
                run("pg_restore", *owner, "--no-owner", "--no-acl", "--exit-on-error", payload=dump)
                if run("psql", *owner, "-XAtc", LITELLM_CHECK) != b"t":
                    raise RuntimeError(LITELLM_TABLES_EMPTY)
            finally:
                if server.poll() is None:
                    server.terminate()
                server.wait(timeout=30)
    print(
        json.dumps(
            {
                "service": "litellm",
                "databaseRestore": "passed",
                "nonemptyTables": 3,
                "fullApplicationRecoveryTested": False,
                "ownersAndACLsVerified": False,
            }
        )
    )


def main() -> None:
    """Run the command-line entry point."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--backup", type=Path, required=True)
    p.add_argument(
        "--service", choices=["authentik", "harbor", "open-webui", "litellm"], default="authentik"
    )
    p.add_argument("--key", type=Path, default=Path.home() / ".config/homelab/identity-backup.key")
    p.add_argument(
        "--local-pg-bin", type=Path, help="Trusted local PostgreSQL 18 bin directory (LiteLLM only)"
    )
    args = p.parse_args()
    if (args.service == "litellm") != (args.local_pg_bin is not None):
        p.error("--local-pg-bin is required for LiteLLM and forbidden for other services")
    encrypted = args.backup.read_bytes()
    if not encrypted.startswith(b.HEADER):
        msg = "Invalid backup format"
        raise SystemExit(msg)
    offset = len(b.HEADER)
    archive = AESGCM(args.key.read_bytes()).decrypt(
        encrypted[offset : offset + 12], encrypted[offset + 12 :], b.HEADER
    )
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        if args.service == "litellm":
            _local_litellm(_litellm_dump(tar), args.local_pg_bin)
            return
        if args.service == "open-webui":
            _restore_webui_database(tar)
            return
        dump, blobs = _verify_database_dump(tar, args.service)
    _run_restore_pod(args.service, dump, blobs)


if __name__ == "__main__":
    main()
