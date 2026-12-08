"""Render a network-isolated Cats image-cache control, never a production release."""

import argparse
import re
from typing import Never

import yaml

from ci.quality.common import command
from ci.quality.public_web import CATALOG

PIN = (
    "harbor.socrat.alchemmist.xyz/homelab/cats@sha256:"
    "af42b0edabcbbfa0541b6ee427ec8ba649ea7aa72429f7245f95c8dbfdb61a18"
)
NODES = ("socrat-0", "socrat-1", "socrat-3", "socrat-5")


def _unreviewed() -> Never:
    """Reject anything that left the reviewed runtime shape."""
    msg = "unreviewed Cats runtime"
    raise ValueError(msg)


def fixture(namespace: str) -> "list[dict[str, object]]":
    """Render pinned pull-only cache pods in a disposable namespace."""
    if not re.fullmatch(r"cats-cache-proof-[0-9]{10}", namespace):
        msg = "disposable namespace required"
        raise ValueError(msg)
    root = CATALOG.parents[2]
    chart = root / "charts/cats"
    rendered = command(
        [
            "helm",
            "template",
            "cats",
            str(chart),
            "-n",
            namespace,
            "-f",
            str(root / "deploy/cats/values.yaml"),
        ]
    ).stdout
    docs = [x for x in yaml.safe_load_all(rendered) if x]
    try:
        (sa,) = [x for x in docs if x["kind"] == "ServiceAccount"]
        (dep,) = [x for x in docs if x["kind"] == "Deployment"]
        spec = dep["spec"]["template"]["spec"]
        (container,) = spec["containers"]
        if (
            sa["metadata"] != {"name": "cats", "namespace": namespace}
            or sa.get("automountServiceAccountToken") is not False
            or spec.get("serviceAccountName") != "cats"
            or spec.get("automountServiceAccountToken") is not False
            or container["image"] != PIN
            or container["ports"] != [{"containerPort": 5173}]
            or (
                container.get("readinessProbe")
                != {
                    "httpGet": {"path": "/", "port": 5173},
                    "periodSeconds": 5,
                    "timeoutSeconds": 2,
                    "failureThreshold": 2,
                }
            )
            or (
                container.get("livenessProbe")
                != {
                    "httpGet": {"path": "/", "port": 5173},
                    "initialDelaySeconds": 15,
                    "periodSeconds": 30,
                    "timeoutSeconds": 3,
                    "failureThreshold": 3,
                }
            )
            or set(container) - {"readinessProbe", "livenessProbe"}
            != {"name", "image", "imagePullPolicy", "ports", "resources"}
            or container["imagePullPolicy"] != "IfNotPresent"
        ):
            _unreviewed()
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        reason = "unreviewed Cats runtime"
        raise ValueError(reason) from exc
    policy = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": "no-network", "namespace": namespace},
        "spec": {
            "podSelector": {},
            "policyTypes": ["Ingress", "Egress"],
            "ingress": [],
            "egress": [],
        },
    }
    pods = [
        {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {"name": node, "namespace": namespace},
            "spec": {
                "nodeSelector": {"kubernetes.io/hostname": node},
                "restartPolicy": "Never",
                "automountServiceAccountToken": False,
                "enableServiceLinks": False,
                "serviceAccountName": "cats",
                "containers": [{**container, "imagePullPolicy": "Never"}],
            },
        }
        for node in NODES
    ]
    return [policy, sa, *pods]


def main() -> None:
    """Emit the cache-fixture manifests for one disposable namespace."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("namespace")
    ns = parser.parse_args().namespace
    print(yaml.safe_dump_all(fixture(ns)))


if __name__ == "__main__":
    main()
