"""Render an isolated, suspended one-object comparison. Never contact Kubernetes."""

import argparse
import json
import re
from urllib.parse import urlsplit

from .readback import ENDPOINT
from .source import WARM_ENDPOINT

NAMESPACE = "cattle-monitoring-system"
IMAGE = (
    "harbor.socrat.alchemmist.xyz/homelab/thanos-check@sha256:"
    "382847493c75a3cdf2253f9bca30411494a39ab532a75e914babf8c86a5f5da6"
)
_INVALID = "invalid run or digest"


def _network(name: str) -> dict[str, object]:
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": name, "namespace": NAMESPACE},
        "spec": {
            "podSelector": {"matchLabels": {"migration-id": name}},
            "policyTypes": ["Ingress", "Egress"],
            "ingress": [],
            "egress": [
                {
                    "to": [
                        {"podSelector": {"matchLabels": {"app": urlsplit(endpoint).hostname}}}
                        for endpoint in (WARM_ENDPOINT, ENDPOINT)
                    ],
                    "ports": [{"protocol": "TCP", "port": 9000}],
                },
                {
                    "to": [
                        {
                            "namespaceSelector": {
                                "matchLabels": {"kubernetes.io/metadata.name": "kube-system"}
                            },
                            "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
                        }
                    ],
                    "ports": [{"protocol": protocol, "port": 53} for protocol in ("TCP", "UDP")],
                },
            ],
        },
    }


def _volumes(name: str) -> list[dict[str, object]]:
    volumes: list[dict[str, object]] = []
    for mount, secret, key in (
        ("source", "thanos-warm-store-reader", "objstore.yml"),
        ("candidate", "thanos-warm-s5-store-reader", "objstore.yml"),
        ("trust", "thanos-warm-api-tls", "ca.crt"),
        ("review", f"{name}-review", "object.json"),
    ):
        volumes.append(
            {
                "name": mount,
                "secret": {
                    "secretName": secret,
                    "defaultMode": 0o444,
                    "items": [{"key": key, "path": key}],
                },
            }
        )
    volumes.extend(
        {
            "name": mount,
            "persistentVolumeClaim": {
                "claimName": f"{name}-{mount}",
                "readOnly": mount == "observer",
            },
        }
        for mount in ("observer", "evidence")
    )
    return volumes


def render(run_id: str, review_sha256: str) -> list[dict[str, object]]:
    """Return policy first, then an inert Job with no unsuspend or apply option."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,30}[a-z0-9]", run_id) or not re.fullmatch(
        r"[a-f0-9]{64}", review_sha256
    ):
        raise ValueError(_INVALID)
    name = f"s5-check-{run_id}"
    volumes = _volumes(name)
    container = {
        "name": "compare",
        "image": IMAGE,
        "command": ["python3", "-I", "-B", "-m", "scripts.thanos_migration.check_object"],
        "env": [
            {"name": "CHECK_RUN_ID", "value": run_id},
            {"name": "CHECK_REVIEW_SHA256", "value": review_sha256},
            {"name": "AWS_EC2_METADATA_DISABLED", "value": "true"},
        ],
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        },
        "resources": {
            "requests": {"cpu": "50m", "memory": "96Mi"},
            "limits": {"cpu": "500m", "memory": "256Mi"},
        },
        "volumeMounts": [
            {"name": v["name"], "mountPath": f"/{v['name']}", "readOnly": v["name"] != "evidence"}
            for v in volumes
        ],
    }
    pod = {
        "automountServiceAccountToken": False,
        "enableServiceLinks": False,
        "imagePullSecrets": [{"name": "thanos-check-harbor-pull"}],
        "restartPolicy": "Never",
        "nodeSelector": {"kubernetes.io/hostname": "socrat-5"},
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": 65532,
            "runAsGroup": 65532,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "containers": [container],
        "volumes": volumes,
    }
    labels = {"migration-id": name, "thanos-warm-client": "seed", "warm-s5-migration": "import"}
    job: dict[str, object] = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "namespace": NAMESPACE},
        "spec": {
            "suspend": True,
            "backoffLimit": 0,
            "activeDeadlineSeconds": 900,
            "ttlSecondsAfterFinished": 3600,
            "template": {"metadata": {"labels": labels}, "spec": pod},
        },
    }
    return [_network(name), job]


def main() -> None:
    """Write the Kubernetes List to stdout without credentials or object identities."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    parser.add_argument("review_sha256")
    args = parser.parse_args()
    print(
        json.dumps(
            {
                "apiVersion": "v1",
                "kind": "List",
                "items": render(args.run_id, args.review_sha256),
            }
        )
    )


if __name__ == "__main__":
    main()
