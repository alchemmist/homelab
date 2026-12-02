#!/usr/bin/env python3
"""Exercise the rendered Tavrik runtime using disposable local Docker resources."""

import argparse
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    """Validate published images and Helm config without Kubernetes or corporate access."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docker-config", required=True, type=Path)
    args = parser.parse_args()
    prefix = "tavrik-smoke-" + uuid.uuid4().hex[:12]
    endpoint = (
        os.environ.get("DOCKER_HOST")
        or subprocess.check_output(
            ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
            text=True,
        ).strip()
    )
    if not endpoint.startswith("unix://"):
        raise ValueError("The smoke requires a local Docker Unix socket")
    docker = ["docker", "--host", endpoint, "--config", str(args.docker_config)]
    created_containers: list[str] = []
    created_volumes: list[str] = []
    network_created = False

    def command(
        arguments: list[str], *, check: bool = True, data: str | None = None
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            arguments,
            input=data,
            text=True,
            capture_output=True,
            check=check,
            timeout=180,
        )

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
    objects = [item for item in yaml.safe_load_all(rendered) if item]
    by_name = {(item["kind"], item["metadata"]["name"]): item for item in objects}
    web = by_name["Deployment", "tavrik"]["spec"]["template"]["spec"]
    database = by_name["Deployment", "tavrik-database"]["spec"]["template"]["spec"]
    containers = {item["name"]: item for item in web["containers"]}
    (migration,) = web["initContainers"]
    (db_container,) = database["containers"]
    fixtures = {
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
    # Each resource is unique, recorded only after creation, and removed on exit.
    with tempfile.TemporaryDirectory(prefix=prefix + "-") as temporary:
        private = Path(temporary)
        private.chmod(0o700)
        config_files: dict[tuple[str, str], Path] = {}
        for obj in objects:
            if obj["kind"] == "ConfigMap":
                for key, value in obj["data"].items():
                    path = private / (obj["metadata"]["name"] + "-" + key)
                    path.write_text(value)
                    path.chmod(0o644)
                    config_files[obj["metadata"]["name"], key] = path
        volumes: dict[str, str] = {}

        def launch(
            name: str,
            pod: dict,
            container: dict,
            *,
            foreground: bool = False,
            readonly_photos: bool = False,
            command_override: list[str] | None = None,
        ) -> subprocess.CompletedProcess:
            identity = pod["securityContext"]["runAsUser"]
            environment: dict[str, str] = {}
            for entry in container.get("env", []):
                if "valueFrom" in entry:
                    ref = entry["valueFrom"]["secretKeyRef"]
                    value = fixtures[ref["name"]][ref["key"]]
                else:
                    value = str(entry["value"])
                environment[entry["name"]] = re.sub(
                    r"\$\((\w+)\)", lambda match: environment[match[1]], value
                )
            env_file = private / (name + ".env")
            env_file.touch(mode=0o600)
            env_file.write_text("".join(f"{key}={value}\n" for key, value in environment.items()))
            argv = docker + [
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
                argv += ["--network", "container:" + prefix + "-backend"]
            else:
                argv += ["--network", prefix]
            if container is db_container:
                argv += ["--network-alias", "tavrik-database"]
            if container["name"] == "backend":
                argv += ["--publish", "127.0.0.1::8080"]
            definitions = {volume["name"]: volume for volume in pod["volumes"]}
            for mount in container.get("volumeMounts", []):
                volume = definitions[mount["name"]]
                target = mount["mountPath"]
                if "persistentVolumeClaim" in volume:
                    claim = volume["persistentVolumeClaim"]["claimName"]
                    option = f"type=volume,source={volumes[claim]},target={target}"
                    if mount.get("readOnly") or (readonly_photos and claim == "tavrik-photos"):
                        option += ",readonly"
                    argv += ["--mount", option]
                elif "configMap" in volume:
                    path = config_files[volume["configMap"]["name"], mount["subPath"]]
                    argv += [
                        "--mount",
                        f"type=bind,source={path},target={target},readonly",
                    ]
                else:
                    size = volume["emptyDir"]["sizeLimit"].replace("Mi", "m")
                    argv += [
                        "--tmpfs",
                        f"{target}:rw,size={size},uid={identity},gid={identity}",
                    ]
            assert not container.get("args") or container.get("command"), (
                "args-only overrides need explicit smoke support"
            )
            invocation = command_override or (
                container.get("command", []) + container.get("args", [])
            )
            if invocation:
                argv += ["--entrypoint", invocation[0]]
            argv += [container["image"], *invocation[1:]]
            created_containers.append(name)
            return command(argv, check=False)

        def remove_web() -> None:
            for name in [prefix + "-frontend", prefix + "-backend"]:
                command(docker + ["rm", "--force", name], check=False)

        def start_web(*, readonly_photos: bool = False) -> str:
            assert (
                launch(
                    prefix + "-backend",
                    web,
                    containers["backend"],
                    readonly_photos=readonly_photos,
                ).returncode
                == 0
            )
            assert launch(prefix + "-frontend", web, containers["frontend"]).returncode == 0
            address = command(docker + ["port", prefix + "-backend", "8080/tcp"]).stdout.strip()
            return "http://" + address

        def response(origin: str, path: str) -> tuple[int, dict, bytes]:
            try:
                with urllib.request.urlopen(origin + path, timeout=5) as reply:
                    return reply.status, dict(reply.headers), reply.read()
            except urllib.error.HTTPError as error:
                return error.code, dict(error.headers), error.read()

        def wait_status(origin: str, expected: int) -> None:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                try:
                    if response(origin, "/health/ready")[0] == expected:
                        return
                except (OSError, TimeoutError):
                    pass
                time.sleep(0.5)
            raise AssertionError(f"Readiness did not reach {expected}")

        def verify_liveness(origin: str) -> None:
            for name, container in containers.items():
                probe = container["livenessProbe"]
                if "exec" in probe:
                    command(docker + ["exec", prefix + "-" + name, *probe["exec"]["command"]])
                else:
                    assert "httpGet" in probe, "unsupported runtime liveness probe"
                    request = probe["httpGet"]
                    port = request["port"]
                    if isinstance(port, str):
                        port = next(
                            item["containerPort"]
                            for item in container["ports"]
                            if item["name"] == port
                        )
                    assert port == 8080 and request.get("scheme", "HTTP") == "HTTP"
                    assert not request.get("host") and not request.get("httpHeaders")
                    assert response(origin, request["path"])[0] == 200

        try:
            for image in {
                migration["image"],
                containers["frontend"]["image"],
                db_container["image"],
            }:
                command(docker + ["pull", "--platform", "linux/amd64", image])
            command(docker + ["network", "create", prefix])
            network_created = True
            for obj in objects:
                if obj["kind"] == "PersistentVolumeClaim":
                    claim = obj["metadata"]["name"]
                    name = prefix + "-" + claim
                    command(docker + ["volume", "create", name])
                    created_volumes.append(name)
                    volumes[claim] = name
            assert launch(prefix + "-database", database, db_container).returncode == 0
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                ready = command(
                    docker
                    + [
                        "exec",
                        prefix + "-database",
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
                raise AssertionError("Database did not initialize")
            assert launch(prefix + "-migrate", web, migration, foreground=True).returncode == 0
            assert (
                launch(prefix + "-migrate-repeat", web, migration, foreground=True).returncode == 0
            )
            origin = start_web()
            wait_status(origin, 200)
            verify_liveness(origin)
            command(docker + ["exec", prefix + "-frontend", "nginx", "-t"])
            for path in [
                "/",
                "/orders/example",
                "/assets/build/app.js",
                "/assets/build/app.css",
                "/assets/build/zxing_reader.wasm",
            ]:
                status, headers, body = response(origin, path)
                assert status == 200 and body, path
                assert headers.get("X-Frame-Options") == "DENY"
            status, headers, _ = response(origin, "/assets/static/photo-place-complete.svg")
            assert status == 200 and headers.get("X-Frame-Options") == "SAMEORIGIN"
            assert headers.get("X-Content-Type-Options") == "nosniff"
            assert headers.get("Referrer-Policy") == "no-referrer"
            assert response(origin, "/api/orders")[0] == 401
            marker = "<?php $db=new PDO(getenv('DB_DSN'),getenv('DB_USER'),getenv('DB_PASSWORD')); $db->exec('CREATE TABLE smoke_marker (value INT)'); $db->exec('INSERT INTO smoke_marker VALUES (73)'); file_put_contents(getenv('PHOTO_STORAGE_ROOT').'/smoke-marker','retained');"
            command(docker + ["exec", "-i", prefix + "-backend", "php"], data=marker)
            command(docker + ["stop", prefix + "-database"])
            wait_status(origin, 503)
            verify_liveness(origin)
            assert (
                launch(prefix + "-migrate-failed", web, migration, foreground=True).returncode != 0
            )
            command(docker + ["rm", prefix + "-database"])
            assert launch(prefix + "-database", database, db_container).returncode == 0
            wait_status(origin, 200)
            remove_web()
            origin = start_web(readonly_photos=True)
            wait_status(origin, 503)
            verify_liveness(origin)
            remove_web()
            origin = start_web()
            wait_status(origin, 200)
            verify = "<?php $db=new PDO(getenv('DB_DSN'),getenv('DB_USER'),getenv('DB_PASSWORD')); if((int)$db->query('SELECT value FROM smoke_marker')->fetchColumn()!==73 || file_get_contents(getenv('PHOTO_STORAGE_ROOT').'/smoke-marker')!=='retained') exit(1); echo 'retained';"
            assert (
                command(docker + ["exec", "-i", prefix + "-backend", "php"], data=verify).stdout
                == "retained"
            )
            print(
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
            )
        finally:
            for name in reversed(list(dict.fromkeys(created_containers))):
                command(docker + ["rm", "--force", name], check=False)
            for name in created_volumes:
                command(docker + ["volume", "rm", name], check=False)
            if network_created:
                command(docker + ["network", "rm", prefix], check=False)


if __name__ == "__main__":
    os.umask(0o077)
    main()
