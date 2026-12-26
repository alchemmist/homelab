"""Print two offline strategic merge patches; never contact a cluster or read credentials."""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

IMAGE = (
    "harbor.socrat.alchemmist.xyz/homelab/push-dispatch@"
    "sha256:c9c121af15f89332c7fb32ac0c630dae8044773f3538acf361ba64435ceb5668"
)
OWNERS = {"blog-updates-worker": "blog-updates-worker", "wiki-openapi-worker": "wiki-openapi"}


PINS = {
    "blog-updates-worker": {
        "stages.py": "a71c0644dd38cfe6f455d8f16758a00e82444452fbe7c1b498bfcab40a8d832b",
        "server.py": "b2f6d1429957750a1f98dbc3089f3744b220a64c3b604c975b540cd59b3129ae",
        "engine.py": "267eae538c6192d6bae65e5208054dcee370935c2caf5a4d691aea8c8a4f32b5",
        "github.py": "f7ea3d1d4c546188138b74b14d8c25353260f7d7adbbb4b5daa960ca2d06af43",
    },
    "wiki-openapi-worker": {
        "stages.py": "6d0e8715286ed1f35536192d5dfc3b4698ecb861932b9419664a30535b5d2586",
        "server.py": "f57250f86f2d7bd903427756d1c6fe60ace6228b9cd333f487f87f8769f99d9b",
        "engine.py": "b69f4da1eac08b044a16d27486600588dd0d3b2a76dbf506c0af24fa5210957f",
        "github.py": "f70c7be87c2119cef41f97987d009ca9f22e265c5dfd7f903206af0fc41a3295",
    },
}


def loopback_source(tenant: str, folder: Path) -> dict[str, object]:
    """Rebind only the reviewed runtime modules without changing the original ConfigMap."""
    data: dict[str, str] = {}
    for name, digest in PINS[tenant].items():
        raw = (folder / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            msg = "Worker source drift: stop before rendering"
            raise ValueError(msg)
        data[name] = raw.decode()
    listener = "ThreadingHTTPServer(('0.0.0.0', 8080), Handler)"
    if data["server.py"].count(listener) != 1:
        raise ValueError
    data["server.py"] = data["server.py"].replace(
        listener, "ThreadingHTTPServer(('127.0.0.1', 8080), Handler)"
    )
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "immutable": True,
        "metadata": {"name": tenant + "-loopback-v1", "namespace": "automation"},
        "data": data,
    }


def patches(tenant: str, image: str) -> list[dict[str, object]]:
    """Keep the worker on loopback and expose only the authenticated queue gateway."""
    if tenant not in OWNERS or image != IMAGE:
        raise ValueError
    meta = {"name": tenant, "namespace": "automation"}
    broker = "socrat-rabbitmq-" + tenant
    db = tenant + "-ledger"
    gateway = {
        "name": "push-dispatch",
        "image": image,
        "ports": [{"name": "handoff", "containerPort": 8081}],
        "env": [
            {"name": "TENANT", "value": tenant},
            {"name": "LISTEN_BIND", "valueFrom": {"fieldRef": {"fieldPath": "status.podIP"}}},
            {
                "name": "WORKER_TOKEN",
                "valueFrom": {"secretKeyRef": {"name": OWNERS[tenant], "key": "WORKER_TOKEN"}},
            },
            {
                "name": "DATABASE_URL",
                "valueFrom": {"secretKeyRef": {"name": db, "key": "DATABASE_URL"}},
            },
        ],
        "readinessProbe": {"httpGet": {"path": "/healthz", "port": "handoff"}, "timeoutSeconds": 3},
        "volumeMounts": [
            {"name": "amqps", "mountPath": "/rabbitmq", "readOnly": True},
            {"name": "pg-ca", "mountPath": "/pg", "readOnly": True},
        ],
        "resources": {
            "requests": {"cpu": "20m", "memory": "64Mi"},
            "limits": {"cpu": "500m", "memory": "256Mi"},
        },
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": 1000,
            "readOnlyRootFilesystem": True,
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
        },
    }
    worker = {
        "name": "worker",
        "env": [{"name": "LISTEN_BIND", "value": "127.0.0.1"}],
        "readinessProbe": None,
    }
    volumes = [
        {"name": "code", "configMap": {"name": tenant + "-loopback-v1"}},
        {
            "name": "amqps",
            "secret": {
                "secretName": broker,
                "items": [
                    {"key": k, "path": k}
                    for k in ("ca.crt", "RABBITMQ_USERNAME", "RABBITMQ_PASSWORD")
                ],
            },
        },
        {
            "name": "pg-ca",
            "secret": {"secretName": db, "items": [{"key": "ca.crt", "path": "ca.crt"}]},
        },
    ]
    pod = {
        "containers": [worker, gateway],
        "volumes": volumes,
        "imagePullSecrets": [{"name": "push-dispatch-harbor-pull"}],
    }
    return [
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": meta,
            "spec": {
                "replicas": 1,
                "strategy": {"type": "Recreate"},
                "template": {
                    "metadata": {"labels": {"socrat.io/push-ledger": tenant}},
                    "spec": pod,
                },
            },
        },
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": meta,
            "spec": {"ports": [{"port": 8080, "targetPort": "handoff"}]},
        },
    ]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tenant", choices=tuple(OWNERS))
    parser.add_argument("image")
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    candidate = loopback_source(args.tenant, args.source)
    changes = patches(args.tenant, args.image)
    with os.fdopen(
        os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w"
    ) as stream:
        json.dump(candidate, stream)
    sys.stdout.write(json.dumps(changes, indent=2) + "\n")
