"""Private SPI evidence alias only, not the RustFS console or the object backend."""

import hashlib
import json
from typing import cast

import yaml

from ci.quality.common import command
from ci.quality.public_web_catalog import ROOT

HOST = "spi-evidence.socrat.alchemmist.xyz"
CANONICAL = "rustfs.socrat.alchemmist.xyz"
DRIFT = "unreviewed RustFS evidence alias"


def render(catalog: "dict[str, object]") -> "dict[str, object]":
    """Keep the shared SAN ownership intact while publishing just the alias route."""
    pins = cast(
        "dict[str, dict[str, object]]",
        cast("dict[str, object]", catalog["hosts"])["identity"],
    )
    rustfs_hosts = {
        h
        for h, p in pins.items()
        if str(p.get("tlsSourceName")) == "rustfs-browser-tls"
    }
    if rustfs_hosts != {HOST, CANONICAL} or any(
        str(pins[h].get("dns")) != "managed" for h in (HOST, CANONICAL)
    ):
        raise ValueError(DRIFT)
    verify_rustfs_owner()
    rule = f"Host(`{HOST}`) && PathPrefix(`/`)"
    return {
        "http": {
            "routers": {
                "spi-evidence-alias": {
                    "entryPoints": ["websecure"],
                    "tls": {},
                    "priority": 150,
                    "rule": rule,
                    "service": "spi-evidence-gateway",
                }
            },
            "services": {
                "spi-evidence-gateway": {
                    "loadBalancer": {
                        "passHostHeader": True,
                        "servers": [
                            {
                                "url": "http://rustfs-gateway.identity.svc.cluster.local:8080"
                            }
                        ],
                    }
                }
            },
        }
    }


def verify_rustfs_owner() -> None:
    """Verify the complete reviewed release, including protected and public readers."""
    spec = cast(
        "dict[str, object]",
        yaml.safe_load((ROOT / "deploy/argocd/apps/rustfs.yaml").read_text())["spec"],
    )
    if (
        "sources" in spec
        or spec["destination"]
        != {"server": "https://kubernetes.default.svc", "namespace": "rustfs"}
        or spec["source"]
        != {
            "repoURL": "https://github.com/alchemmist/homelab.git",
            "targetRevision": "main",
            "path": "charts/rustfs",
            "helm": {
                "releaseName": "rustfs",
                "valueFiles": ["values-foundation-live.yaml"],
            },
        }
    ):
        raise ValueError(DRIFT)
    chart = ROOT / "charts/rustfs"
    docs = list(
        yaml.safe_load_all(
            command(
                [
                    "helm",
                    "template",
                    "rustfs",
                    str(chart),
                    "-n",
                    "rustfs",
                    "-f",
                    str(chart / "values-foundation-live.yaml"),
                ]
            ).stdout
        )
    )
    if (
        hashlib.sha256(
            json.dumps(docs, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        != "13e42d924582e20f730b5383a15197f5fa77312467a4e28ce173399b72185694"
    ):
        raise ValueError(DRIFT)
