"""Offline Monori/www/VPN dispatcher compiler; no certificate or API access."""

import argparse
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from typing import cast

import yaml

from ci.quality.closed_root_backend import entries, view
from ci.quality.moscow_www_split import fixture as www_fixture

HOST = "monori.alchemmist.xyz"


def fixture(
    route: object, blog: object, blog_service: object, ingress: object, service: object
) -> dict[str, object]:
    """Extend the reviewed split with the exact opted-in Monori frontend objects.

    Inputs may contain API-defaulted fields. Output references only disposable
    fixture certificates, never Kubernetes Secrets or production key material.
    """
    out = www_fixture(route, blog, blog_service)
    ing, svc = view(ingress), view(service)
    for obj, kind, api in ((ing, "Ingress", "networking.k8s.io/v1"), (svc, "Service", "v1")):
        meta = view(obj["metadata"])
        if (
            (obj.get("kind"), obj.get("apiVersion"), meta.get("namespace"), meta.get("name"))
            != (kind, api, "monori", "monori")
            or meta.get("deletionTimestamp")
            or any(k.startswith("traefik.") for k in view(meta.get("annotations", {})))
        ):
            failure = "Monori owner changed"
            raise ValueError(failure)
    spec = view(ing["spec"])
    if view(view(ing["metadata"]).get("labels", {})).get(
        "homelab.alchemmist.xyz/public-web"
    ) != "true" or spec != {
        "ingressClassName": "traefik",
        "tls": [{"hosts": [HOST], "secretName": "monori-tls"}],
        "rules": [
            {
                "host": HOST,
                "http": {
                    "paths": [
                        {
                            "path": "/",
                            "pathType": "Prefix",
                            "backend": {"service": {"name": "monori", "port": {"number": 80}}},
                        }
                    ]
                },
            }
        ],
    }:
        failure = "Monori route changed"
        raise ValueError(failure)
    backend = view(svc["spec"])
    cluster_ip: object = backend["clusterIP"]
    if (
        backend.get("selector") != {"app": "monori"}
        or backend.get("type") != "ClusterIP"
        or backend.get("ports")
        != [{"name": "http", "port": 80, "targetPort": "http", "protocol": "TCP"}]
        or IPv4Address(cast("str", cluster_ip)) not in IPv4Network("10.43.0.0/16")
    ):
        failure = "Monori frontend Service changed"
        raise ValueError(failure)
    http = view(out["http"])
    routers = view(http["routers"])
    services = view(http["services"])
    routers["monori"] = {
        "entryPoints": ["websecure"],
        "rule": f"Host(`{HOST}`)",
        "service": "monori",
        "tls": {},
    }
    services["monori"] = {"loadBalancer": {"servers": [{"url": f"http://{cluster_ip}:80"}]}}
    tls = view(out["tls"])
    entries(tls["certificates"]).append(
        {"certFile": "/fixture/monori.crt", "keyFile": "/fixture/monori.key"}
    )
    return out


def main() -> None:
    """Compile five local YAML objects to a closed Traefik dynamic file.

    Certificates must be disposable synthetic files mounted under /fixture.
    This does not start Traefik, read Secrets, or validate runtime readiness.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("route", "blog", "blog-service", "ingress", "service"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    documents = [
        yaml.safe_load(getattr(args, name).read_text())
        for name in ("route", "blog", "blog-service", "ingress", "service")
    ]
    print(yaml.safe_dump(fixture(*documents), sort_keys=False), end="")


if __name__ == "__main__":
    main()
