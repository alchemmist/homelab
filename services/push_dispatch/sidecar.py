"""Print two offline strategic merge patches; never contact a cluster or read credentials."""

import argparse
import json
import re
import sys

OWNERS = {"blog-updates-worker": "blog-updates-worker", "wiki-openapi-worker": "wiki-openapi"}


def patches(tenant: str, image: str) -> list[dict[str, object]]:
    """Keep the worker on loopback and expose only the authenticated queue gateway."""
    if tenant not in OWNERS or not re.fullmatch(
        r"harbor[.]socrat[.]alchemmist[.]xyz/homelab/push-dispatch@sha256:[a-f0-9]{64}", image
    ):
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
    pod = {"containers": [worker, gateway], "volumes": volumes}
    return [
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": meta,
            "spec": {"replicas": 1, "strategy": {"type": "Recreate"}, "template": {"spec": pod}},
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
    args = parser.parse_args()
    sys.stdout.write(json.dumps(patches(args.tenant, args.image), indent=2) + "\n")
