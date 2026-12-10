"""Render a bounded mesh-only pair rehearsal. Does not call the Kubernetes API."""

import json
from pathlib import Path

NAME = "moscow-private-direct-pair-check"
NS = "traefik-moscow"
MESH = "10.250.0.40"
PORTS = {
    "web": ("tcp", 49580, 80),
    "sharedweb": ("tcp", 49543, 443),
    "dns-tcp": ("tcp", 49553, 32053),
    "vpn-tcp-a": ("tcp", 49583, 32083),
    "vpn-tcp-b": ("tcp", 49584, 32084),
    "vpn-udp-443": ("udp", 49543, 443),
    "wg": ("udp", 49585, 32085),
    "awg": ("udp", 49586, 32086),
}


def render() -> dict[str, object]:
    """Render the ConfigMap and Pod pair with mesh-only, high-port entrypoints.

    No low ports, wildcards or public IPs appear, so no
    CAP_NET_BIND_SERVICE is ever needed.
    """
    import yaml

    root = Path(__file__).resolve().parents[3]
    image = yaml.safe_load((root / "charts/traefik-moscow/values.yaml").read_text())["image"]
    dynamic: dict[str, dict[str, dict[str, object]]] = {
        proto: {"routers": {}, "services": {}} for proto in ("tcp", "udp")
    }
    args = [
        "--global.checknewversion=false",
        "--global.sendanonymoususage=false",
        "--providers.file.directory=/entry",
        "--entrypoints.websecure.address=127.0.0.1:49544/tcp",
    ]
    for name, (proto, port, upstream) in PORTS.items():
        args.append(f"--entrypoints.{name}.address={MESH}:{port}/{proto}")
        if name in ("web", "sharedweb"):
            continue
        d = dynamic[proto]
        router = {"entryPoints": [name], "service": name}
        d["routers"][name] = router
        if proto == "tcp":
            router["rule"] = "HostSNI(`*`)"
        suffix = "." if name in ("wg", "awg") else ""
        d["services"][name] = {
            "loadBalancer": {
                "servers": [
                    {"address": f"vpn-transit.vpn-transit.svc.cluster.local{suffix}:{upstream}"}
                ]
            }
        }
    meta = {"name": NAME, "namespace": NS}
    cm = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": meta,
        "immutable": True,
        "data": {"dedicated.yaml": json.dumps(dynamic)},
    }
    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": meta,
        "spec": {
            "restartPolicy": "Never",
            "activeDeadlineSeconds": 120,
            "terminationGracePeriodSeconds": 1,
            "nodeSelector": {"kubernetes.io/hostname": "socrat-4"},
            "tolerations": [
                {
                    "key": "homelab.io/bootstrap",
                    "operator": "Exists",
                    "effect": "NoSchedule",
                }
            ],
            "hostNetwork": True,
            "dnsPolicy": "ClusterFirstWithHostNet",
            "automountServiceAccountToken": False,
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": 65532,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "volumes": [
                {
                    "name": "config",
                    "projected": {
                        "sources": [
                            {
                                "configMap": {
                                    "name": "moscow-local-sni",
                                    "items": [{"key": "monori.yaml", "path": "web.yaml"}],
                                }
                            },
                            {
                                "configMap": {
                                    "name": NAME,
                                    "items": [
                                        {
                                            "key": "dedicated.yaml",
                                            "path": "dedicated.yaml",
                                        }
                                    ],
                                }
                            },
                        ]
                    },
                }
            ],
            "containers": [
                {
                    "name": "direct",
                    "image": image,
                    "imagePullPolicy": "Never",
                    "args": args,
                    "volumeMounts": [{"name": "config", "mountPath": "/entry", "readOnly": True}],
                    "resources": {
                        "requests": {"cpu": "30m", "memory": "48Mi"},
                        "limits": {"memory": "192Mi"},
                    },
                    "securityContext": {
                        "allowPrivilegeEscalation": False,
                        "readOnlyRootFilesystem": True,
                        "capabilities": {"drop": ["ALL"]},
                    },
                }
            ],
        },
    }
    return {"apiVersion": "v1", "kind": "List", "items": [cm, pod]}


if __name__ == "__main__":
    print(json.dumps(render()))
