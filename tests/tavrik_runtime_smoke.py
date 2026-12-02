"""Exercise the rendered Tavrik runtime using disposable local Docker resources."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
import uuid
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, cast
from urllib.parse import urlparse

import yaml

if TYPE_CHECKING:
    from tests.tavrik_contract import Node

ROOT = Path(__file__).resolve().parents[1]
HTTP_PORT = 8080


def command(
    arguments: list[str], *, check: bool = True, data: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run one bounded local subprocess without printing private inputs."""
    return subprocess.run(
        arguments, input=data, text=True, capture_output=True, check=check, timeout=180
    )


class Smoke:
    """Own all disposable local resources for one rendered-runtime acceptance run."""

    def __init__(self, docker_config: Path, private: Path) -> None:
        """Read rendered inputs and materialize only private synthetic fixtures."""
        self.private = private
        self.prefix = "tavrik-smoke-" + uuid.uuid4().hex[:12]
        endpoint = (
            os.environ.get("DOCKER_HOST")
            or subprocess.check_output(
                ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
                text=True,
            ).strip()
        )
        if not endpoint.startswith("unix://"):
            message = "The smoke requires a local Docker Unix socket"
            raise ValueError(message)
        self.docker = ["docker", "--host", endpoint, "--config", str(docker_config)]
        self.created_containers: list[str] = []
        self.created_volumes: list[str] = []
        self.network_created = False
        rendered = command(
            [
                "helm",
                "template",
                "tavrik",
                str(ROOT / "charts/tavrik"),
                "--namespace",
                "tavrik",
                "-f",
                str(ROOT / "deploy/tavrik/values.yaml"),
            ]
        ).stdout
        self.objects = [cast("Node", item) for item in yaml.safe_load_all(rendered) if item]
        self.by_name = {(item["kind"], item["metadata"]["name"]): item for item in self.objects}
        self.web = self.by_name["Deployment", "tavrik"]["spec"]["template"]["spec"]
        self.database = self.by_name["Deployment", "tavrik-database"]["spec"]["template"]["spec"]
        self.containers = {item["name"]: item for item in self.web["containers"]}
        (self.migration,) = self.web["initContainers"]
        (self.db_container,) = self.database["containers"]
        self.fixtures = {
            "tavrik-db": {
                "database": "tavrik",
                "username": "tavrik",
                "password": secrets.token_hex(24),
                "root-password": secrets.token_hex(24),
            },
            "tavrik-app": {
                "APP_SECRET": secrets.token_hex(32),
                "LDAP_URL": "ldaps://directory.invalid:636",
                "LDAP_UPN_SUFFIX": "fixture.invalid",
                "BI_DSN": "dblib:host=127.0.0.1:1433;dbname=fixture",
                "BI_USER": "fixture",
                "BI_PASSWORD": secrets.token_hex(24),
            },
        }
        self.private.chmod(0o700)
        self.config_files: dict[tuple[str, str], Path] = {}
        for obj in self.objects:
            if obj["kind"] == "ConfigMap":
                for key, value in obj["data"].items():
                    path = self.private / (obj["metadata"]["name"] + "-" + key)
                    path.write_text(value)
                    path.chmod(0o644)
                    self.config_files[obj["metadata"]["name"], key] = path
        self.volumes: dict[str, str] = {}

    def launch(
        self,
        name: str,
        pod: Node,
        container: Node,
        *,
        foreground: bool = False,
        readonly_photos: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        """Start one disposable container from its rendered configuration."""
        identity = pod["securityContext"]["runAsUser"]
        environment: dict[str, str] = {}
        for entry in container.get("env", []):
            if "valueFrom" in entry:
                ref = entry["valueFrom"]["secretKeyRef"]
                value = self.fixtures[ref["name"]][ref["key"]]
            else:
                value = str(entry["value"])
            environment[entry["name"]] = re.sub(
                "\\$\\((\\w+)\\)", lambda match: environment[match[1]], value
            )
        env_file = self.private / (name + ".env")
        env_file.touch(mode=0o600)
        env_file.write_text("".join((f"{key}={value}\n" for key, value in environment.items())))
        argv = [
            *self.docker,
            "run",
            "--name",
            name,
            "--platform",
            "linux/amd64",
            "--user",
            f"{identity}:{identity}",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--env-file",
            str(env_file),
        ]
        if not foreground:
            argv += ["--detach"]
        if container["name"] == "frontend":
            argv += ["--network", "container:" + self.prefix + "-backend"]
        else:
            argv += ["--network", self.prefix]
        if container is self.db_container:
            argv += ["--network-alias", "tavrik-database"]
        if container["name"] == "backend":
            argv += ["--publish", f"127.0.0.1::{HTTP_PORT}"]
        argv.extend(self.mounts(pod, container, readonly_photos=readonly_photos))
        assert not container.get("args") or container.get("command"), (
            "args-only overrides need explicit smoke support"
        )
        invocation = [*container.get("command", []), *container.get("args", [])]
        if invocation:
            argv += ["--entrypoint", invocation[0]]
        argv += [container["image"], *invocation[1:]]
        self.created_containers.append(name)
        return command(argv, check=False)

    def remove_web(self) -> None:
        """Remove only this smoke run's web containers."""
        for name in [self.prefix + "-frontend", self.prefix + "-backend"]:
            command([*self.docker, "rm", "--force", name], check=False)

    def start_web(self, *, readonly_photos: bool = False) -> str:
        """Start the shared-network web pair and return its loopback origin."""
        assert (
            self.launch(
                self.prefix + "-backend",
                self.web,
                self.containers["backend"],
                readonly_photos=readonly_photos,
            ).returncode
            == 0
        )
        assert (
            self.launch(self.prefix + "-frontend", self.web, self.containers["frontend"]).returncode
            == 0
        )
        address = command(
            [*self.docker, "port", self.prefix + "-backend", "8080/tcp"]
        ).stdout.strip()
        return "http://" + address

    def response(self, origin: str, path: str) -> tuple[int, dict[str, str], bytes]:
        """Read the full HTTP response, including expected error responses."""
        address = urlparse(origin)
        assert address.scheme == "http"
        assert address.hostname == "127.0.0.1"
        connection = http.client.HTTPConnection("127.0.0.1", address.port, timeout=5)
        try:
            connection.request("GET", path)
            reply = connection.getresponse()
            return reply.status, dict(reply.getheaders()), reply.read()
        finally:
            connection.close()

    def wait_status(self, origin: str, expected: int) -> None:
        """Wait for the requested readiness result with a bounded deadline."""
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                if self.response(origin, "/health/ready")[0] == expected:
                    return
            except (OSError, TimeoutError):
                pass
            time.sleep(0.5)
        message = f"Readiness did not reach {expected}"
        raise AssertionError(message)

    def verify_liveness(self, origin: str) -> None:
        """Execute the actual supported probes without advancing external dependencies."""
        for name, container in self.containers.items():
            probe = container["livenessProbe"]
            if "exec" in probe:
                command([*self.docker, "exec", self.prefix + "-" + name, *probe["exec"]["command"]])
            else:
                assert "httpGet" in probe, "unsupported runtime liveness probe"
                request = probe["httpGet"]
                port = request["port"]
                if isinstance(port, str):
                    port = next(
                        item["containerPort"] for item in container["ports"] if item["name"] == port
                    )
                assert port == HTTP_PORT
                assert request.get("scheme", "HTTP") == "HTTP"
                assert not request.get("host")
                assert not request.get("httpHeaders")
                assert self.response(origin, request["path"])[0] == HTTPStatus.OK

    def wait_database_ready(self) -> None:
        """Allow the same bounded database recovery before initial use and reuse."""
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            ready = command(
                [
                    *self.docker,
                    "exec",
                    self.prefix + "-database",
                    "healthcheck.sh",
                    "--connect",
                    "--innodb_initialized",
                ],
                check=False,
            )
            if ready.returncode == 0:
                break
            time.sleep(0.5)
        else:
            message = "Database did not initialize"
            raise AssertionError(message)

    def prepare(self) -> None:
        """Prepare isolated images, volumes, database and repeatable migrations."""
        for image in {
            self.migration["image"],
            self.containers["frontend"]["image"],
            self.db_container["image"],
        }:
            command([*self.docker, "pull", "--platform", "linux/amd64", image])
        command([*self.docker, "network", "create", self.prefix])
        self.network_created = True
        for obj in self.objects:
            if obj["kind"] == "PersistentVolumeClaim":
                claim = obj["metadata"]["name"]
                name = self.prefix + "-" + claim
                command([*self.docker, "volume", "create", name])
                self.created_volumes.append(name)
                self.volumes[claim] = name
        assert (
            self.launch(self.prefix + "-database", self.database, self.db_container).returncode == 0
        )
        self.wait_database_ready()
        assert (
            self.launch(
                self.prefix + "-migrate", self.web, self.migration, foreground=True
            ).returncode
            == 0
        )
        assert (
            self.launch(
                self.prefix + "-migrate-repeat", self.web, self.migration, foreground=True
            ).returncode
            == 0
        )

    def run(self) -> None:
        """Exercise healthy, failed and recreated runtime states."""
        self.prepare()
        origin = self.start_web()
        self.wait_status(origin, 200)
        self.verify_liveness(origin)
        command([*self.docker, "exec", self.prefix + "-frontend", "nginx", "-t"])
        for path in [
            "/",
            "/orders/example",
            "/assets/build/app.js",
            "/assets/build/app.css",
            "/assets/build/zxing_reader.wasm",
        ]:
            status, headers, body = self.response(origin, path)
            assert status == HTTPStatus.OK, path
            assert body, path
            assert headers.get("X-Frame-Options") == "DENY"
        status, headers, _ = self.response(origin, "/assets/static/photo-place-complete.svg")
        assert status == HTTPStatus.OK
        assert headers.get("X-Frame-Options") == "SAMEORIGIN"
        assert headers.get("X-Content-Type-Options") == "nosniff"
        assert headers.get("Referrer-Policy") == "no-referrer"
        assert self.response(origin, "/api/orders")[0] == HTTPStatus.UNAUTHORIZED
        marker = (
            "<?php $db=new PDO(getenv('DB_DSN'),getenv('DB_USER'),getenv('DB_PASSWORD')); "
            "$db->exec('CREATE TABLE smoke_marker (value INT)'); "
            "$db->exec('INSERT INTO smoke_marker VALUES (73)'); "
            "file_put_contents(getenv('PHOTO_STORAGE_ROOT').'/smoke-marker','retained');"
        )
        command([*self.docker, "exec", "-i", self.prefix + "-backend", "php"], data=marker)
        command([*self.docker, "stop", self.prefix + "-database"])
        self.wait_status(origin, 503)
        self.verify_liveness(origin)
        assert (
            self.launch(
                self.prefix + "-migrate-failed", self.web, self.migration, foreground=True
            ).returncode
            != 0
        )
        command([*self.docker, "rm", self.prefix + "-database"])
        assert (
            self.launch(self.prefix + "-database", self.database, self.db_container).returncode == 0
        )
        self.wait_database_ready()
        self.wait_status(origin, 200)
        self.remove_web()
        origin = self.start_web(readonly_photos=True)
        self.wait_status(origin, 503)
        self.verify_liveness(origin)
        self.remove_web()
        origin = self.start_web()
        self.wait_status(origin, 200)
        verify = (
            "<?php $db=new PDO(getenv('DB_DSN'),getenv('DB_USER'),getenv('DB_PASSWORD')); "
            "if((int)$db->query('SELECT value FROM smoke_marker')->fetchColumn()!==73 || "
            "file_get_contents(getenv('PHOTO_STORAGE_ROOT').'/smoke-marker')!=='retained') "
            "exit(1); echo 'retained';"
        )
        assert (
            command(
                [*self.docker, "exec", "-i", self.prefix + "-backend", "php"], data=verify
            ).stdout
            == "retained"
        )
        sys.stdout.write(
            json.dumps(
                {
                    "result": "passed",
                    "checks": [
                        "nginx-config",
                        "migrations-idempotent",
                        "migration-failure",
                        "http-assets",
                        "anonymous-401",
                        "database-outage",
                        "readonly-photo-outage",
                        "recreation-persistence",
                    ],
                }
            )
            + "\n"
        )

    def cleanup(self) -> None:
        """Remove only the uniquely named resources created by this smoke."""
        removals = [
            ("container", name, ["rm", "--force", name])
            for name in reversed(list(dict.fromkeys(self.created_containers)))
        ]
        removals.extend(("volume", name, ["volume", "rm", name]) for name in self.created_volumes)
        if self.network_created:
            removals.append(("network", self.prefix, ["network", "rm", self.prefix]))
        failures: list[dict[str, str]] = []
        for kind, name, arguments in removals:
            try:
                result = command([*self.docker, *arguments], check=False)
            except (subprocess.TimeoutExpired, OSError) as error:
                reason = type(error).__name__
            else:
                if result.returncode == 0:
                    continue
                reason = f"exit {result.returncode}"
            failures.append({"kind": kind, "name": name, "reason": reason})
        if failures:
            sys.stderr.write(json.dumps({"cleanup_failures": failures}) + "\n")

    def mounts(self, pod: Node, container: Node, *, readonly_photos: bool) -> list[str]:
        """Translate the supported PVC, config and temporary mounts."""
        identity = pod["securityContext"]["runAsUser"]
        argv: list[str] = []
        definitions = {volume["name"]: volume for volume in pod["volumes"]}
        for mount in container.get("volumeMounts", []):
            volume = definitions[mount["name"]]
            target = mount["mountPath"]
            if "persistentVolumeClaim" in volume:
                claim = volume["persistentVolumeClaim"]["claimName"]
                option = f"type=volume,source={self.volumes[claim]},target={target}"
                if mount.get("readOnly") or (readonly_photos and claim == "tavrik-photos"):
                    option += ",readonly"
                argv += ["--mount", option]
            elif "configMap" in volume:
                path = self.config_files[volume["configMap"]["name"], mount["subPath"]]
                argv += ["--mount", f"type=bind,source={path},target={target},readonly"]
            else:
                size = volume["emptyDir"]["sizeLimit"].replace("Mi", "m")
                argv += ["--tmpfs", f"{target}:rw,size={size},uid={identity},gid={identity}"]
        return argv


def main() -> None:
    """Run the opt-in manual smoke against a local Docker engine."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docker-config", required=True, type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="tavrik-runtime-") as temporary:
        smoke = Smoke(args.docker_config, Path(temporary))
        try:
            smoke.run()
        finally:
            smoke.cleanup()


if __name__ == "__main__":
    os.umask(0o077)
    main()
