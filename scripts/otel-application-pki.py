"""Provision dedicated native application client leaves, not application rollout.

Never reads any Secret/private key. Narrow reader cannot issue certs or read the
CA, host leaves or any unrelated Secret. Certificate mirroring/reload is a
separate maintained lifecycle gate before SDK rollout.
"""

import argparse
import importlib.util
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Mapping

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "application_bootstrap", ROOT / "scripts/otel-production-bootstrap.py"
)
if SPEC is None or SPEC.loader is None:
    reason = "Application bootstrap module could not be located for loading"
    raise RuntimeError(reason)
BOOTSTRAP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BOOTSTRAP)
NS = "cattle-monitoring-system"
SA = "otel-application-credentials"
APPS = ["harbor", "litellm", "vllm", "open-webui", "lms", "wishlist", "monori"]


def resources() -> "list[dict[str, object]]":
    """Describe the certificate leaves, service account and narrow reader role."""
    labels = {
        "app.kubernetes.io/part-of": "homelab-otel",
        "homelab-otel-role": "application-client",
    }
    objects: list[dict[str, object]] = []
    for app in APPS:
        name = "otel-app-tls-" + app
        objects.append(
            {
                "apiVersion": "cert-manager.io/v1",
                "kind": "Certificate",
                "metadata": {"name": name, "namespace": NS, "labels": labels},
                "spec": {
                    "secretName": name,
                    "commonName": "otel-app-" + app,
                    "duration": "2160h",
                    "renewBefore": "720h",
                    "privateKey": {
                        "algorithm": "ECDSA",
                        "size": 256,
                        "rotationPolicy": "Always",
                    },
                    "usages": ["digital signature", "client auth"],
                    "issuerRef": {"name": "otel-ca", "kind": "Issuer"},
                },
            }
        )
    objects.append(
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": SA, "namespace": NS, "labels": labels},
            "automountServiceAccountToken": False,
        }
    )
    objects.append(
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": {"name": SA, "namespace": NS, "labels": labels},
            "rules": cast(
                "list[object]",
                [
                    {
                        "apiGroups": [""],
                        "resources": ["secrets"],
                        "resourceNames": ["otel-app-tls-" + app for app in APPS],
                        "verbs": ["get"],
                    }
                ],
            ),
        }
    )
    objects.append(
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "RoleBinding",
            "metadata": {"name": SA, "namespace": NS, "labels": labels},
            "roleRef": cast(
                "dict[str, object]",
                {
                    "apiGroup": "rbac.authorization.k8s.io",
                    "kind": "Role",
                    "name": SA,
                },
            ),
            "subjects": cast(
                "list[object]", [{"kind": "ServiceAccount", "name": SA, "namespace": NS}]
            ),
        }
    )
    return objects


def assess(
    resource: str,
    verb: str,
    name: str | None = None,
    group: str = "",
    namespace: str = NS,
) -> bool:
    """Ask the API whether the dedicated reader may perform one exact action."""
    attributes = {
        "namespace": namespace,
        "verb": verb,
        "group": group,
        "resource": resource,
    }
    if name is not None:
        attributes["name"] = name
    document = {
        "apiVersion": "authorization.k8s.io/v1",
        "kind": "SubjectAccessReview",
        "spec": {
            "user": "system:serviceaccount:" + NS + ":" + SA,
            "groups": [
                "system:serviceaccounts",
                "system:serviceaccounts:" + NS,
                "system:authenticated",
            ],
            "resourceAttributes": attributes,
        },
    }
    result = cast(
        "Mapping[str, object]",
        cast(
            "Mapping[str, object]",
            BOOTSTRAP.kube("create", "-f", "-", "-o", "json", document=document),
        )["status"],
    )
    if result.get("evaluationError"):
        msg = "RBAC evaluation failed; denial is not certified"
        raise ValueError(msg)
    return result.get("allowed") is True


def run(output: Path) -> None:
    """Provision the application leaf certificates and verify the narrow role.

    The existing bootstrap wrapper deliberately suppresses wait
    stdout and never logs keys.
    """
    os.umask(0o077)
    if output.exists():
        msg = "Preserve existing application PKI observations"
        raise ValueError(msg)
    desired = resources()
    listed = BOOTSTRAP.kube("-n", NS, "get", "certificates", "-o", "json")
    existing = cast("list[Mapping[str, object]]", listed["items"])
    specs = {
        cast("str", cast("Mapping[str, object]", item["metadata"])["name"]): cast(
            "Mapping[str, object]", item["spec"]
        )
        for item in existing
    }
    for item in desired:
        item_map = cast("Mapping[str, object]", item)
        name = cast("str", cast("Mapping[str, object]", item_map["metadata"])["name"])
        if item_map["kind"] == "Certificate" and name in specs:
            actual = specs[name]
            if any(
                actual.get(key) != value
                for key, value in cast("Mapping[str, object]", item_map["spec"]).items()
            ):
                msg = "Existing certificate identity differs; do not overwrite"
                raise ValueError(msg)
    BOOTSTRAP.kube(
        "apply",
        "-f",
        "-",
        "-o",
        "json",
        document={"apiVersion": "v1", "kind": "List", "items": cast("list[object]", desired)},
    )
    BOOTSTRAP.kube(
        "-n",
        NS,
        "wait",
        "--for=condition=Ready",
        "certificate",
        "-l",
        "homelab-otel-role=application-client",
        "--timeout=60s",
    )
    read_allowed = {app: assess("secrets", "get", "otel-app-tls-" + app) for app in APPS}
    forbidden = {
        "caPrivateKeyRead": assess("secrets", "get", "otel-root-ca"),
        "hostPrivateKeyRead": assess("secrets", "get", "otel-tls-socrat-0"),
        "listAllSecrets": assess("secrets", "list"),
        "certificateCreation": assess("certificates", "create", group="cert-manager.io"),
        "deploymentPatch": assess("deployments", "patch", "litellm", group="apps", namespace="llm"),
    }
    if not all(read_allowed.values()) or any(forbidden.values()):
        msg = "Dedicated application reader is missing or overprivileged"
        raise ValueError(msg)
    checked = BOOTSTRAP.kube(
        "-n",
        NS,
        "get",
        "certificates",
        "-l",
        "homelab-otel-role=application-client",
        "-o",
        "json",
    )
    observed = cast("list[Mapping[str, object]]", checked["items"])
    report = {
        "collectedAt": datetime.now(UTC).isoformat(),
        "applicationDeploymentsChanged": False,
        "privateKeysReadByThisTool": False,
        "secretValuesSaved": False,
        "dedicatedClientCertificatesReady": len(observed) == len(APPS)
        and all(
            any(
                condition["type"] == "Ready" and condition["status"] == "True"
                for condition in cast(
                    "list[Mapping[str, object]]",
                    cast("Mapping[str, object]", item.get("status", {})).get("conditions", []),
                )
            )
            for item in observed
        ),
        "namedClientLeafReadAllowed": read_allowed,
        "forbiddenPermissionsAllowed": forbidden,
        "renewalMirrorAndSdkReloadStillRequired": True,
        "internalSdkCoverageComplete": False,
        "certificates": [
            {
                "name": cast("Mapping[str, object]", item["metadata"])["name"],
                "notBefore": cast("Mapping[str, object]", item.get("status", {})).get("notBefore"),
                "notAfter": cast("Mapping[str, object]", item.get("status", {})).get("notAfter"),
                "renewalTime": cast("Mapping[str, object]", item.get("status", {})).get(
                    "renewalTime"
                ),
                "revision": cast("Mapping[str, object]", item.get("status", {})).get("revision"),
            }
            for item in observed
        ],
    }
    if report["dedicatedClientCertificatesReady"] is not True:
        msg = "Not all dedicated application leaves are ready"
        raise ValueError(msg)
    with open(output, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    print(
        json.dumps(
            {
                key: report[key]
                for key in [
                    "dedicatedClientCertificatesReady",
                    "applicationDeploymentsChanged",
                    "privateKeysReadByThisTool",
                    "renewalMirrorAndSdkReloadStillRequired",
                ]
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.output)
