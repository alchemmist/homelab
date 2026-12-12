"""Disposable TLS MariaDB fixture; never a source of deployed database resources."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    import subprocess
    from pathlib import Path

    from tests.support.tavrik_contract import Node

HOST = "mariadb-common-primary.mariadb.svc.cluster.local"
WRONG_HOST = "wrong-host.invalid"
IMAGE = (
    "docker.io/library/mariadb@"
    "sha256:a794d9eb009e20de605858a11f32f63b4075cbd197c650436f0e3b457e4caed7"
)


class Runner(Protocol):
    """Bounded subprocess interface used by the local fixture."""

    def __call__(
        self, arguments: list[str], *, check: bool = True, data: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        """Capture command output without exposing private fixture inputs."""
        ...


@dataclass
class DatabaseFixture:
    """Local server inputs and isolated credentials used by rendered app clients."""

    pod: Node
    container: Node
    tls: Path
    run: Runner

    def provision(self, docker: list[str], prefix: str, passwords: dict[str, str]) -> None:
        """Create bounded synthetic accounts and a foreign-database denial target.

        Both passwords are generated hexadecimal fixture
        values, never real credentials.
        """
        statements = [
            "CREATE DATABASE IF NOT EXISTS tavrik;",
            "CREATE DATABASE IF NOT EXISTS foreign_fixture;",
            "CREATE TABLE IF NOT EXISTS foreign_fixture.marker (value INT);",
            "CREATE TABLE IF NOT EXISTS tavrik.smoke_marker (value INT);",
        ]
        for username, password, privileges in [
            ("tavrik_app", passwords["tavrik-db"], "SELECT, INSERT, UPDATE, DELETE"),
            (
                "tavrik_migrator",
                passwords["tavrik-db-migration"],
                "SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, DROP, INDEX, REFERENCES",
            ),
        ]:
            assert all(char in "0123456789abcdef" for char in password)
            statements += [
                f"CREATE USER IF NOT EXISTS '{username}'@'%' "
                f"IDENTIFIED BY '{password}' REQUIRE SSL;",
                f"GRANT {privileges} ON tavrik.* TO '{username}'@'%';",
            ]
        self.run(
            [
                *docker,
                "exec",
                "-i",
                prefix + "-database",
                "sh",
                "-ec",
                'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb --user=root --protocol=socket',
            ],
            data="\n".join(statements),
        )


def create_fixture(private: Path, run: Runner) -> DatabaseFixture:
    """Generate private, short-lived test trust and server inputs without network access.

    The containing temporary directory remains 0700 on the
    host; container UID 999 needs to read its bind-mounted
    synthetic server key, and no production key is used.
    """
    tls = private / "fixture-tls"
    tls.mkdir(mode=0o755)
    for name in ["ca", "wrong-ca"]:
        run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=tavrik-fixture-" + name,
                "-keyout",
                str(tls / (name + ".key")),
                "-out",
                str(tls / (name + ".crt")),
            ]
        )
    run(
        [
            "openssl",
            "req",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-subj",
            "/CN=" + HOST,
            "-keyout",
            str(tls / "server.key"),
            "-out",
            str(tls / "server.csr"),
        ]
    )
    (tls / "server.ext").write_text("subjectAltName=DNS:" + HOST + "\n")
    run(
        [
            "openssl",
            "x509",
            "-req",
            "-in",
            str(tls / "server.csr"),
            "-CA",
            str(tls / "ca.crt"),
            "-CAkey",
            str(tls / "ca.key"),
            "-CAcreateserial",
            "-days",
            "1",
            "-extfile",
            str(tls / "server.ext"),
            "-out",
            str(tls / "server.crt"),
        ]
    )
    for name in ["ca.crt", "server.crt", "server.key"]:
        (tls / name).chmod(0o644)
    tls_mounts: list[Node] = [
        {"name": "database-tls", "mountPath": "/tls/" + name, "subPath": name, "readOnly": True}
        for name in ["ca.crt", "server.crt", "server.key"]
    ]
    container: Node = {
        "name": "database",
        "image": IMAGE,
        "env": [
            {"name": "TMPDIR", "value": "/run/fixture-tmp"},
            {
                "name": "MARIADB_ROOT_PASSWORD",
                "valueFrom": {
                    "secretKeyRef": {
                        "name": "fixture-db-root",
                        "key": "password",
                    }
                },
            },
        ],
        "command": [
            "docker-entrypoint.sh",
            "mariadbd",
            "--ssl-ca=/tls/ca.crt",
            "--ssl-cert=/tls/server.crt",
            "--ssl-key=/tls/server.key",
            "--require-secure-transport=ON",
        ],
        "volumeMounts": [
            {"name": "database", "mountPath": "/var/lib/mysql"},
            {"name": "database-run", "mountPath": "/run/mysqld"},
            {"name": "database-tmp", "mountPath": "/run/fixture-tmp"},
            *tls_mounts,
        ],
    }
    pod: Node = {
        "securityContext": {"runAsUser": 999},
        "volumes": [
            {"name": "database", "persistentVolumeClaim": {"claimName": "fixture-database"}},
            {"name": "database-run", "emptyDir": {"sizeLimit": "8Mi"}},
            {"name": "database-tmp", "emptyDir": {"sizeLimit": "64Mi"}},
            {"name": "database-tls", "configMap": {"name": "fixture-db-tls"}},
        ],
    }
    return DatabaseFixture(pod, container, tls, run)
