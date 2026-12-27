"""Provision stock cert-manager PKI and narrowly scoped host credential readers.

Requires the operator's explicit production/data-loss authorization. Does not
change scrape ownership, existing storage, routing, or datasource identities.
"""

import argparse
import json
import os
import shlex
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Mapping

NAMESPACED_SUBCOMMAND_DEPTH = 3

NS = "cattle-monitoring-system"
LABELS = {"app.kubernetes.io/part-of": "homelab-otel"}
NODES = {
    "socrat-0": "10.250.0.1",
    "socrat-1": "10.250.0.3",
    "socrat-2": "10.250.0.2",
    "socrat-3": "10.250.0.5",
    "socrat-4": "10.250.0.40",
}


def kube(*args: str, document: "Mapping[str, object] | None" = None) -> "dict[str, object] | None":
    """Run one kubectl operation through the pinned SSH host wrapper.

    kubectl wait and delete emit human-readable output rather than
    resource JSON; their exit status is checked first, so a
    successful deletion is never mistaken for a parser failure or
    retried only because its text was not JSON.
    """
    result = subprocess.run(
        [
            "ssh",
            "-F",
            os.environ.get(
                "HOMELAB_OTEL_SSH_CONFIG", str(Path.home() / ".ssh/homelab-otel-migration.conf")
            ),
            "-o",
            "BatchMode=yes",
            "socrat-0",
            shlex.join(["kubectl", *args]),
        ],
        input=json.dumps(document) if document is not None else None,
        text=True,
        capture_output=True,
        timeout=90,
        check=False,
    )
    if result.returncode:
        msg = "Kubernetes bootstrap operation failed; sensitive response omitted"
        raise RuntimeError(msg)
    command = (
        args[2]
        if len(args) >= NAMESPACED_SUBCOMMAND_DEPTH and args[0] in {"-n", "--namespace"}
        else args[0]
    )
    if command in {"wait", "delete"}:
        return None
    return cast(
        "dict[str, object] | None", json.loads(result.stdout) if result.stdout.strip() else None
    )


def resource(
    kind: str,
    name: str,
    spec: "Mapping[str, object] | None" = None,
    api: str = "cert-manager.io/v1",
) -> "dict[str, object]":
    """Describe one namespaced resource carrying the homelab OTEL labels."""
    obj: dict[str, object] = {
        "apiVersion": api,
        "kind": kind,
        "metadata": {"name": name, "namespace": NS, "labels": LABELS},
    }
    if spec is not None:
        obj["spec"] = spec
    return obj


def resources(
    contract: "Mapping[str, object]", prometheus_service_ip: str, _pod: object
) -> "list[dict[str, object]]":
    """Describe the stock cert-manager PKI and the narrowly scoped readers."""
    out = [
        resource("Issuer", "otel-bootstrap-selfsigned", {"selfSigned": {}}),
        resource(
            "Certificate",
            "otel-root-ca",
            {
                "secretName": "otel-root-ca",
                "isCA": True,
                "commonName": "homelab-native-otel-ca",
                "duration": "87600h",
                "renewBefore": "8760h",
                "privateKey": {"algorithm": "ECDSA", "size": 256},
                "issuerRef": {"name": "otel-bootstrap-selfsigned", "kind": "Issuer"},
            },
        ),
        resource("Issuer", "otel-ca", {"ca": {"secretName": "otel-root-ca"}}),
    ]
    receiver_dns = {
        "socrat-0": [f"otel-trace-gateway.{NS}.svc.cluster.local"],
        "socrat-1": [f"otel-application-ingress.{NS}.svc.cluster.local"],
    }
    names: list[tuple[str, list[str], list[str]]] = [
        (node, [ip], receiver_dns.get(node, [])) for node, ip in NODES.items()
    ]
    names.append(
        (
            "cluster",
            [prometheus_service_ip, "127.0.0.1"],
            ["kube-prometheus-stack-prometheus." + NS + ".svc"],
        )
    )
    for name, ips, dns in names:
        spec: dict[str, object] = {
            "secretName": "otel-tls-" + name,
            "commonName": "otel-" + name,
            "duration": "2160h",
            "renewBefore": "720h",
            "issuerRef": {"name": "otel-ca", "kind": "Issuer"},
            "privateKey": {"algorithm": "ECDSA", "size": 256, "rotationPolicy": "Always"},
            "usages": ["digital signature", "server auth", "client auth"],
            "ipAddresses": ips,
        }
        if dns:
            spec["dnsNames"] = dns
        out.append(resource("Certificate", "otel-tls-" + name, spec))
    for node in NODES:
        name = "otel-host-" + node
        out.append(resource("ServiceAccount", name, api="v1"))
        rules = [
            {
                "apiGroups": [""],
                "resources": ["secrets"],
                "resourceNames": ["otel-tls-" + node],
                "verbs": ["get"],
            },
            {
                "apiGroups": [""],
                "resources": ["serviceaccounts/token"],
                "resourceNames": [name],
                "verbs": ["create"],
            },
        ]
        if node == "socrat-0":
            rules.append(
                {
                    "apiGroups": [""],
                    "resources": ["secrets"],
                    "resourceNames": ["otel-source-auth"],
                    "verbs": ["get", "patch"],
                }
            )
        out.append(
            {
                "apiVersion": "rbac.authorization.k8s.io/v1",
                "kind": "Role",
                "metadata": {"name": name, "namespace": NS, "labels": LABELS},
                "rules": rules,
            }
        )
        out.append(
            {
                "apiVersion": "rbac.authorization.k8s.io/v1",
                "kind": "RoleBinding",
                "metadata": {"name": name, "namespace": NS, "labels": LABELS},
                "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": name},
                "subjects": [{"kind": "ServiceAccount", "name": name, "namespace": NS}],
            }
        )
    required_keys = cast("list[Mapping[str, str]]", contract["requiredSecretKeys"])
    for namespace in sorted({ref["namespace"] for ref in required_keys}):
        name = "otel-source-secret-reader"
        obj: dict[str, object] = {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": {"name": name, "namespace": namespace, "labels": LABELS},
            "rules": [
                {
                    "apiGroups": [""],
                    "resources": ["secrets"],
                    "resourceNames": sorted(
                        {ref["secret"] for ref in required_keys if ref["namespace"] == namespace}
                    ),
                    "verbs": ["get"],
                }
            ],
        }
        out.append(obj)
        out.append(
            {
                "apiVersion": "rbac.authorization.k8s.io/v1",
                "kind": "RoleBinding",
                "metadata": {"name": name, "namespace": namespace, "labels": LABELS},
                "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": name},
                "subjects": [
                    {"kind": "ServiceAccount", "name": "otel-host-socrat-0", "namespace": NS}
                ],
            }
        )
    return out


def run(bundle: Path, output: Path) -> None:
    """Provision the native OTEL bootstrap artifacts under one protected output.

    kubectl -o json returns a TokenRequest with its expiration, and
    only the private output files retain it.
    """
    os.umask(0o077)
    output.mkdir(mode=0o700, exist_ok=True)
    if (output / "bootstrap.json").exists():
        msg = "Completed bootstrap exists; inspect before reissuing credentials"
        raise ValueError(msg)
    contract = cast("dict[str, object]", json.loads((bundle / "contract.json").read_text()))
    service = kube("-n", NS, "get", "service", "kube-prometheus-stack-prometheus", "-o", "json")
    if service is None:
        message = "Prometheus service query returned no JSON document"
        raise ValueError(message)
    pod = kube(
        "-n", NS, "get", "pod", "prometheus-kube-prometheus-stack-prometheus-0", "-o", "json"
    )
    objects = resources(
        contract, cast("str", cast("Mapping[str, object]", service["spec"])["clusterIP"]), pod
    )
    kube(
        "apply",
        "-f",
        "-",
        "-o",
        "json",
        document={"apiVersion": "v1", "kind": "List", "items": cast("list[object]", objects)},
    )
    kube(
        "-n",
        NS,
        "wait",
        "--for=condition=Ready",
        "certificate",
        "-l",
        "app.kubernetes.io/part-of=homelab-otel",
        "--timeout=180s",
        "-o",
        "json",
    )
    refs: list[dict[str, str]] = []
    mirrored: dict[str, object] = {}
    for index, reference in enumerate(
        cast("list[Mapping[str, str]]", contract["requiredSecretKeys"])
    ):
        secret = cast(
            "dict[str, object]",
            kube("-n", reference["namespace"], "get", "secret", reference["secret"], "-o", "json"),
        )
        value = cast("Mapping[str, object]", secret["data"])[reference["key"]]
        key = "source-" + str(index)
        mirrored[key] = value
        refs.append({**reference, "targetKey": key})
    mirror = resource("Secret", "otel-source-auth", api="v1")
    mirror.update(type="Opaque", data=mirrored)
    kube("apply", "-f", "-", "-o", "json", document=mirror)
    ca = cast(
        "str",
        cast(
            "Mapping[str, object]",
            cast(
                "dict[str, object]",
                kube("-n", NS, "get", "configmap", "kube-root-ca.crt", "-o", "json"),
            )["data"],
        )["ca.crt"],
    )
    for node in NODES:
        directory = output / node
        directory.mkdir(mode=0o700)
        token = cast(
            "dict[str, object]",
            kube("-n", NS, "create", "token", "otel-host-" + node, "--duration=24h", "-o", "json"),
        )
        (directory / "token.json").write_text(json.dumps(token["status"]))
        (directory / "kubernetes-ca.crt").write_text(ca)
        (directory / "credentials.json").write_text(
            json.dumps(
                {
                    "namespace": NS,
                    "node": node,
                    "serviceAccount": "otel-host-" + node,
                    "apiServer": "https://10.250.0.1:6443",
                    "secret": "otel-tls-" + node,
                    "sourceReferences": cast("list[object]", refs) if node == "socrat-0" else [],
                }
            )
        )
    (output / "contract.json").write_text(json.dumps(contract, indent=2))
    (output / "bootstrap.json").write_text(
        json.dumps(
            {
                "provisioned": True,
                "productionScrapeOwnershipChanged": False,
                "privateCAKeyDistributedToAgents": False,
                "hostCount": len(NODES),
                "prometheusServiceIP": cast("Mapping[str, object]", service["spec"])["clusterIP"],
            },
            indent=2,
        )
    )
    print(json.dumps({"provisioned": True, "scrapeOwnershipChanged": False}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.bundle, args.output)
