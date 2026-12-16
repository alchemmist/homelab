"""Shared portal, fund quotes and public object reader; never route to S3 directly."""

import hashlib
import json

import yaml

from ci.quality.common import command
from ci.quality.public_web_catalog import CATALOG, ROOT
from services.public_entry.evidence_alias import verify_rustfs_owner

HOST = "socrat.alchemmist.xyz"
DRIFT = "unreviewed portal/reader composition"


def render() -> "dict[str, object]":
    """Keep the quote and reader prefixes separate from the portal fallback."""
    verify_rustfs_owner()
    hosts = yaml.safe_load(CATALOG.read_text())["hosts"]
    if hosts["socrat-home"].get(HOST) != {
        "dns": "managed",
        "tlsSourceName": "socrat-home-tls",
    } or hosts["identity"].get(HOST) != {"dns": "managed"}:
        raise ValueError(DRIFT)
    spec = yaml.safe_load((ROOT / "deploy/argocd/apps/socrat-home.yaml").read_text())["spec"]
    if (
        "sources" in spec
        or spec["destination"]
        != {"server": "https://kubernetes.default.svc", "namespace": "socrat-home"}
        or spec["source"]
        != {
            "repoURL": "https://github.com/alchemmist/homelab.git",
            "targetRevision": "main",
            "path": "charts/socrat-home",
            "helm": {
                "releaseName": "socrat-home",
                "valueFiles": ["../../deploy/socrat-home/values.yaml"],
                "parameters": [],
            },
        }
    ):
        raise ValueError(DRIFT)
    docs = list(
        yaml.safe_load_all(
            command(
                [
                    "helm",
                    "template",
                    "socrat-home",
                    str(ROOT / "charts/socrat-home"),
                    "-n",
                    "socrat-home",
                    "-f",
                    str(ROOT / "deploy/socrat-home/values.yaml"),
                ]
            ).stdout
        )
    )
    if (
        hashlib.sha256(json.dumps(docs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        != "69a25fbba50dd96a2c18bbff6018e514ec36dbb8062bd6ff13f729abda7a2f07"
    ):
        raise ValueError(DRIFT)
    routers = {}
    services = {}
    for name, path, url in [
        ("moex", "/quotes/", "http://moex.automation.svc.cluster.local:80"),
        ("portal", "/", "http://socrat-home.socrat-home.svc.cluster.local:8080"),
        (
            "reader",
            "/public/",
            "http://rustfs-public-reader.identity.svc.cluster.local:80",
        ),
    ]:
        rule = f"Host(`{HOST}`) && PathPrefix(`{path}`)"
        key = "socrat-home-" + name
        routers[key] = {
            "entryPoints": ["websecure"],
            "tls": {},
            "priority": 155 if name == "reader" else len(rule.encode()),
            "rule": rule,
            "service": key,
        }
        services[key] = {"loadBalancer": {"passHostHeader": True, "servers": [{"url": url}]}}
    return {"http": {"routers": routers, "services": services}}
