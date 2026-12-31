"""Recheck the one external Helm chart's reviewed TLS pin from a local archive."""

import argparse
import hashlib
import json
import tomllib
from pathlib import Path

import yaml

from ci.quality.closed_root_backend import view
from ci.quality.common import command
from ci.quality.public_web import CATALOG, ROOT

ARCHIVE_SHA256 = "7968492da54e6185dfcdb87d51b15cea29b8a07025e263111d20bc77a2e5fb43"
VERSION = "10.20.14"
MSG_NEW_RENDER_REVIEW = "Argo CD release requires a new upstream render review"
MSG_UNEXPECTED_INGRESS = "unexpected Argo CD ingress settings"
MSG_UNREVIEWED_ARCHIVE = "unreviewed Argo CD chart archive"
MSG_PIN_DIFFERS = "Argo CD TLS pin and upstream render differ"


def values() -> dict[str, object]:
    """Read the chart values used by the Kosm platform and offline checks."""
    stack = tomllib.loads((ROOT / "kosm.toml").read_text())
    config = stack["argo-cd"]
    ingress = {**stack["defaults"]["ingress"], **config.get("ingress", {})}
    issuer = ingress.get("issuer")
    if not isinstance(issuer, str) or not issuer.strip():
        msg = "The reviewed Argo CD TLS fixture requires a non-empty ingress issuer"
        raise ValueError(msg)
    transport = yaml.safe_load((ROOT / "deploy/argocd/server-transport.yaml").read_text())
    return {
        "configs": {"params": {"server.insecure": False}},
        "server": {
            "ingress": {
                "controller": "generic",
                "enabled": True,
                "hostname": config["host"],
                "ingressClassName": ingress["class"],
                "tls": True,
                "labels": ingress["labels"],
                "annotations": {"cert-manager.io/cluster-issuer": issuer},
            },
            "service": {
                "annotations": {
                    "traefik.ingress.kubernetes.io/service.serversscheme": "https",
                    "traefik.ingress.kubernetes.io/service.serverstransport": (
                        "argocd-argocd-verified-tls@kubernetescrd"
                    ),
                },
            },
        },
        "extraObjects": [transport],
    }


def owner() -> tuple[str, str, str]:
    """Bind the captured render to the declared chart version and input values."""
    ingress = view(view(values()["server"])["ingress"])
    ns = "argocd"
    host = ingress["hostname"]
    if (
        not isinstance(host, str)
        or ingress["enabled"] is not True
        or ingress["tls"] is not True
        or ingress["ingressClassName"] != "traefik"
        or view(ingress["annotations"]).get("cert-manager.io/cluster-issuer")
        != "letsencrypt-http01"
    ):
        reason = MSG_UNEXPECTED_INGRESS
        raise ValueError(reason)
    return ns, host, "argocd-server-tls"


def verify(path: Path) -> None:
    """Recheck the reviewe upstream render inside the pinned chart archive."""
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != ARCHIVE_SHA256:
            reason = MSG_UNREVIEWED_ARCHIVE
            raise ValueError(reason)
    ns, host, key = owner()
    rendered = command(
        [
            "helm",
            "template",
            "argo-cd",
            str(path),
            "-n",
            ns,
            "-f",
            "-",
            "--show-only",
            "templates/argocd-server/ingress.yaml",
        ],
        stdin=json.dumps(values()),
    ).stdout
    (ing,) = yaml.safe_load_all(rendered)
    spec = ing["spec"]
    meta = ing["metadata"]
    if (
        ing["kind"] != "Ingress"
        or meta.get("namespace", ns) != ns
        or spec["ingressClassName"] != "traefik"
        or meta["annotations"].get("cert-manager.io/cluster-issuer") != "letsencrypt-http01"
        or [r["host"] for r in spec["rules"]] != [host]
        or spec["tls"] != [{"hosts": [host], "secretName": key}]
        or yaml.safe_load(CATALOG.read_text())["hosts"][ns][host].get("tlsSourceName") != key
    ):
        reason = MSG_PIN_DIFFERS
        raise ValueError(reason)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    verify(parser.parse_args().archive)
    print("Verified external Argo CD chart and TLS source reference.")
