"""Disposable Common-like TLS broker and PostgreSQL. Never contact an operator API."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import time
from contextlib import AbstractContextManager, ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    import pytest

DOCKER = shutil.which("docker") or "docker"
pika = import_module("pika")


class Result(Protocol):
    """Passive declare details."""

    message_count: int


class Declare(Protocol):
    """Passive declare reply."""

    method: Result


class Headers(Protocol):
    """Dead-letter metadata."""

    headers: dict[str, list[dict[str, str]]]


class Channel(Protocol):
    """Subset of Pika used by the independent topology operator."""

    def queue_declare(self, queue: str, *, passive: bool = False) -> Declare:
        """Probe a queue."""
        ...

    def queue_bind(self, queue: str, exchange: str, key: str) -> None:
        """Bind the delivery path."""
        ...

    def queue_unbind(self, queue: str, exchange: str, key: str) -> None:
        """Break the delivery path."""
        ...

    def basic_get(
        self, queue: str, *, auto_ack: bool = False
    ) -> tuple[object, Headers | None, bytes | None]:
        """Read a queued message."""
        ...

    def confirm_delivery(self) -> None:
        """Enable publisher confirms."""
        ...

    def basic_publish(
        self, exchange: str, key: str, body: bytes, properties: object = None, *, mandatory: bool
    ) -> None:
        """Publish a mandatory frame."""
        ...


class Client(Protocol):
    """A topology test session with unrestricted use of the installed Pika API."""

    def channel(self) -> Channel:
        """Open a channel."""
        ...


HOME = Path(__file__).resolve().parents[3]
HOST = "rabbitmq-common.rabbitmq.svc.cluster.local"
LANES = ("bot-alerts", "bot-failures", "bot-spi", "bot-wishlist")
ADMIN = "test-operator"


def wait(condition: Callable[[], object], timeout: float = 15) -> None:
    """Poll a state predicate with a hard deadline."""
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise TimeoutError("staging condition not reached")
        time.sleep(0.1)


def certs(path: Path) -> bytes:
    """Mint a test-only trust root and SAN; never write the CA private key."""
    ca_key, key = [rsa.generate_private_key(65537, 2048) for _ in range(2)]
    root = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Disposable CA")])
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .issuer_name(root)
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(days=1))
    )
    ca = (
        builder.subject_name(root)
        .public_key(ca_key.public_key())
        .serial_number(1)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(False, False, False, False, False, True, True, False, False),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    leaf = (
        builder.subject_name(x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, HOST)]))
        .public_key(key.public_key())
        .serial_number(2)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    (path / "key.pem").write_bytes(
        key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    (path / "cert.pem").write_bytes(leaf.public_bytes(pem))
    (path / "ca.crt").write_bytes(ca.public_bytes(pem))
    return ca.public_bytes(pem)


def definitions() -> tuple[dict[str, list[dict[str, object]]], dict[str, str]]:
    """Translate the rendered tenant CRs into Rabbit's definitions import format."""
    docs = subprocess.check_output(
        [
            "helm",
            "template",
            "stage",
            "charts/rabbitmq-platform",
            "-n",
            "rabbitmq",
            "-f",
            "deploy/platform/rabbitmq-platform/messaging-access.yaml",
            "--show-only",
            "templates/tenants.yaml",
        ],
        cwd=HOME,
        timeout=30,
    )
    spec: dict[str, list[dict[str, object]]] = {
        name: []
        for name in (
            "vhosts",
            "users",
            "permissions",
            "exchanges",
            "queues",
            "bindings",
            "policies",
        )
    }
    for doc in yaml.safe_load_all(docs):
        kind, data = doc["kind"], doc.get("spec", {})
        if kind == "Vhost" and data["name"] in LANES:
            spec["vhosts"].append({"name": data["name"]})
            spec["permissions"].append(
                dict(user=ADMIN, vhost=data["name"], configure=".*", write=".*", read=".*")
            )
        if data.get("vhost") not in LANES:
            continue
        row = dict(vhost=data["vhost"], name=data.get("name"))
        if kind == "Permission":
            user = data["userReference"]["name"]
            if not user.startswith("monitor-"):
                spec["permissions"].append(
                    dict(user=user, vhost=data["vhost"], **data["permissions"])
                )
        elif kind == "Exchange":
            spec["exchanges"].append(
                dict(
                    row,
                    type=data["type"],
                    durable=data["durable"],
                    auto_delete=False,
                    internal=False,
                    arguments={},
                )
            )
        elif kind == "Queue":
            spec["queues"].append(
                dict(
                    row,
                    durable=data["durable"],
                    auto_delete=False,
                    arguments={"x-queue-type": data["type"]},
                )
            )
        elif kind == "Binding":
            spec["bindings"].append(
                dict(
                    vhost=row["vhost"],
                    source=data["source"],
                    destination=data["destination"],
                    destination_type=data["destinationType"],
                    routing_key=data["routingKey"],
                    arguments={},
                )
            )
        elif kind == "Policy":
            spec["policies"].append(
                dict(
                    row,
                    pattern=data["pattern"],
                    definition=data["definition"],
                    priority=0,
                    **{"apply-to": data["applyTo"]},
                )
            )
    passwords = {str(entry["user"]): secrets.token_urlsafe(30) for entry in spec["permissions"]}
    assert set(passwords) == {ADMIN, *LANES, *("responder-" + ch for ch in LANES)}
    assert len(spec["queues"]) == 12
    spec["users"] = [dict(name=name, password=value, tags=[]) for name, value in passwords.items()]
    return spec, passwords


def docker(endpoint: str, *args: str) -> str:
    """Restrict all operations to the local Unix socket."""
    return subprocess.check_output(
        [DOCKER, "--host", endpoint, *args], text=True, timeout=45
    ).strip()


@contextmanager
def container(
    endpoint: str, image: str, port: int, path: Path, *args: str
) -> Iterator[tuple[str, int]]:
    """Clean up by container id only; no host mounts, fixed ports or pulls."""
    name = "bot-stage-" + secrets.token_hex(10)
    user, cmd = ("postgres", "postgres") if port == 5432 else ("rabbitmq", "rabbitmq-server")
    cid = docker(
        endpoint,
        "create",
        "--pull=never",
        "--name",
        name,
        "--publish",
        f"127.0.0.1::{port}",
        *args,
        "--entrypoint",
        "/bin/sh",
        image,
        "-ec",
        f"chown -R {user} /stage; exec docker-entrypoint.sh {cmd}",
    )
    try:
        docker(endpoint, "cp", str(path), cid + ":/stage")
        docker(endpoint, "start", cid)
        ip, assigned = docker(endpoint, "port", cid, str(port) + "/tcp").split(":")
        if ip != "127.0.0.1":
            raise RuntimeError("container port not restricted to loopback")
        yield cid, int(assigned)
    finally:
        docker(endpoint, "rm", "-fv", cid)


class Lab:
    """Map the product hostnames only inside this process; preserve TLS SNI."""

    def __init__(self, path: Path) -> None:
        """Build local fixtures before erasing the process environment."""
        self.endpoint = (
            os.getenv("DOCKER_HOST")
            or subprocess.check_output(
                [DOCKER, "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
                text=True,
                timeout=10,
            ).strip()
        )
        if not self.endpoint.startswith("unix:///"):
            raise ValueError("only local Docker sockets are permitted")
        self.stack = ExitStack()
        self.path = path
        self.routes: dict[tuple[str, int], int] = {}
        self.gai = socket.getaddrinfo
        self.broker_path = path / "rabbit"
        self.broker_path.mkdir()
        self.ca = certs(self.broker_path)
        spec, self.passwords = definitions()
        (self.broker_path / "defs.json").write_text(json.dumps(spec))
        (self.broker_path / "broker.conf").write_text("""listeners.tcp = none
listeners.ssl.default = 5671
ssl_options.cacertfile = /stage/ca.crt
ssl_options.certfile = /stage/cert.pem
ssl_options.keyfile = /stage/key.pem
ssl_options.verify = verify_none
ssl_options.fail_if_no_peer_cert = false
definitions.import_backend = local_filesystem
definitions.local.path = /stage/defs.json
""")

    def resolve(self, host: str, port: int, *a: int, **kw: int) -> object:
        """Route connections without external DNS or system changes."""
        if host == "127.0.0.1":
            return self.gai(host, port, *a, **kw)
        if (host, port) not in self.routes:
            raise AssertionError("unexpected network destination")
        return self.gai("127.0.0.1", self.routes[host, port], *a, **kw)

    def project(self, lane: str, responder: bool = False) -> Path:
        """Replace ..data atomically after writing a complete generation."""
        user = ("responder-" if responder else "") + lane
        root = self.path / ("bot" if responder else "producer") / lane
        generation = root / secrets.token_hex(5)
        generation.mkdir(parents=True)
        for k, v in dict(
            HOST=HOST,
            PORT="5671",
            USERNAME=user,
            VHOST=lane,
            PASSWORD=self.passwords[user],
            CA_SHA256=hashlib.sha256(self.ca).hexdigest(),
        ).items():
            (generation / ("RABBITMQ_" + k)).write_text(v)
        (generation / "ca.crt").write_bytes(self.ca)
        (root / "next").symlink_to(generation)
        (root / "next").replace(root / "..data")
        return root

    def login(self, lane: str, user: str = ADMIN) -> AbstractContextManager[Client]:
        """Open a fresh synchronous session with only the test CA trusted."""
        ctx = ssl.create_default_context(cadata=self.ca.decode())
        params = pika.ConnectionParameters(
            host=HOST,
            port=5671,
            virtual_host=lane,
            ssl_options=pika.SSLOptions(ctx, HOST),
            credentials=pika.PlainCredentials(user, self.passwords[user]),
            stack_timeout=6,
            socket_timeout=3,
        )
        return cast("AbstractContextManager[Client]", pika.BlockingConnection(params))

    def ready(self) -> bool:
        """Wait for full TLS and vhost authentication, not just a TCP listener."""
        try:
            with self.login(LANES[0]):
                return True
        except (OSError, pika.exceptions.AMQPError):
            return False

    def start_broker(self) -> None:
        """Start a disposable node with no host data directory."""
        self.rabbit, port = self.stack.enter_context(
            container(
                self.endpoint,
                "rabbitmq:4-alpine",
                5671,
                self.broker_path,
                "--tmpfs",
                "/var/lib/rabbitmq:size=256m",
                "-e",
                "RABBITMQ_CONFIG_FILE=/stage/broker.conf",
            )
        )
        self.routes[HOST, 5671] = port

    def rotate(self) -> None:
        """Generate replacement credentials without altering the running node."""
        self.ca = certs(self.broker_path)
        definitions_path = self.broker_path / "defs.json"
        spec = json.loads(definitions_path.read_bytes())
        for entry in spec["users"]:
            entry["password"] = self.passwords[entry["name"]] = secrets.token_urlsafe(30)
        definitions_path.write_text(json.dumps(spec))

    def replace(self) -> None:
        """Lose the confirmed messages and replace the entire broker."""
        docker(self.endpoint, "kill", self.rabbit)
        self.start_broker()
        wait(self.ready, 40)
        self.project_all()

    def project_all(self) -> None:
        """Atomically hand each client its own generation."""
        for lane in LANES:
            self.project(lane)
            self.project(lane, True)

    @contextmanager
    def run(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[Lab]:
        """Run only on random loopback ports and ephemeral volumes."""
        pg = self.path / "pg"
        pg.mkdir()
        pw = secrets.token_hex(24)
        (pg / "password").write_text(pw)
        with self.stack:
            monkeypatch.setattr(socket, "getaddrinfo", self.resolve)
            self.start_broker()
            postgres, db_port = self.stack.enter_context(
                container(
                    self.endpoint,
                    "postgres:15",
                    5432,
                    pg,
                    "--tmpfs",
                    "/var/lib/postgresql/data:size=256m",
                    "-e",
                    "POSTGRES_PASSWORD_FILE=/stage/password",
                    "-e",
                    "POSTGRES_DB=bot_test",
                )
            )
            self.db_url = f"postgresql+psycopg://postgres:{pw}@127.0.0.1:{db_port}/bot_test"
            wait(self.ready, 40)

            def pg_ready() -> bool:
                try:
                    docker(
                        self.endpoint,
                        "exec",
                        postgres,
                        "pg_isready",
                        "-h",
                        "127.0.0.1",
                        "-U",
                        "postgres",
                        "-d",
                        "bot_test",
                    )
                except subprocess.CalledProcessError:
                    return False
                return True

            wait(pg_ready)
            self.project_all()
            yield self
